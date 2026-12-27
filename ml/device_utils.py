"""Hardware profile selection & VRAM helpers (GTX 1060 sm_61 + RTX 4070 Super)."""

from __future__ import annotations

import gc
import subprocess
from typing import Any

# Pinned CUDA wheel index keeping Pascal (GTX 1060, sm_61) compatible.
TORCH_PIN_VERSION = "2.6.0"
TORCHAUDIO_PIN_VERSION = "2.6.0"
TORCH_CU124_INDEX_URL = "https://download.pytorch.org/whl/cu124"


def select_profile_from_specs(
    *,
    cuda_available: bool,
    gpu_name: str | None = None,
    total_vram_gb: float = 0.0,
    compute_capability: tuple[int, int] | None = None,
    bf16_supported: bool = False,
    requested_device: str = "auto",
    requested_precision: str = "auto",
    requested_batch_size: int | None = None,
) -> dict[str, Any]:
    """Deterministically choose device, precision, batch size, and model variant."""
    warnings: list[str] = []
    req_dev = (requested_device or "auto").strip().lower()
    req_prec = (requested_precision or "auto").strip().lower()

    if req_dev == "cpu" or not cuda_available:
        if req_dev == "cuda" and not cuda_available:
            warnings.append("CUDA requested but unavailable; falling back to CPU.")
        if req_prec not in ("auto", "fp32"):
            warnings.append(
                f"Precision '{req_prec}' is not recommended on CPU; using 'fp32'."
            )
        return {
            "device": "cpu",
            "gpu_name": gpu_name,
            "total_vram_gb": round(float(total_vram_gb), 2),
            "compute_capability": (
                f"{compute_capability[0]}.{compute_capability[1]}"
                if compute_capability
                else None
            ),
            "sm_arch": (
                f"sm_{compute_capability[0]}{compute_capability[1]}"
                if compute_capability
                else None
            ),
            "bf16_supported": bool(bf16_supported),
            "precision": "fp32",
            "batch_size": max(1, int(requested_batch_size or 1)),
            "recommended_model": "ymt3_plus",
            "max_chunk_sec": 30.0,
            "warnings": warnings,
        }

    major = compute_capability[0] if compute_capability else 6
    minor = compute_capability[1] if compute_capability else 1

    # Precision selection
    if req_prec == "auto":
        if major >= 8 and bf16_supported:
            precision = "bf16"
        elif major == 7:
            precision = "fp16"
        else:
            # Pascal (sm_61, e.g. GTX 1060) has no native bf16 and weak fp16 throughput.
            precision = "fp32"
    elif req_prec == "bf16":
        if major >= 8 and bf16_supported:
            precision = "bf16"
        else:
            precision = "fp32"
            warnings.append(
                f"Requested bf16 is not supported on {gpu_name or 'this GPU'} "
                f"(sm_{major}{minor}); downgraded to fp32."
            )
    elif req_prec in ("fp16", "fp32"):
        precision = req_prec
    else:
        precision = "fp32"
        warnings.append(f"Unknown precision '{req_prec}'; using 'fp32'.")

    # VRAM-based batch size, chunk size & model recommendation
    vram = float(total_vram_gb)
    if vram <= 4.5:
        default_batch = 1
        recommended_model = "ymt3_plus"
        max_chunk_sec = 30.0
    elif vram <= 7.0:
        default_batch = 2
        recommended_model = "ymt3_plus"
        max_chunk_sec = 60.0
    else:
        default_batch = 8
        recommended_model = "yptf_moe"
        max_chunk_sec = 120.0

    batch_size = max(1, int(requested_batch_size)) if requested_batch_size else default_batch

    if major <= 6:
        warnings.append(
            f"Pascal GPU detected ({gpu_name or 'GPU'}, sm_{major}{minor}): "
            f"requires torch=={TORCH_PIN_VERSION} ({TORCH_CU124_INDEX_URL}); "
            "cu128+ dropped sm_61."
        )

    return {
        "device": "cuda",
        "gpu_name": gpu_name,
        "total_vram_gb": round(vram, 2),
        "compute_capability": f"{major}.{minor}",
        "sm_arch": f"sm_{major}{minor}",
        "bf16_supported": bool(bf16_supported and major >= 8),
        "precision": precision,
        "batch_size": batch_size,
        "recommended_model": recommended_model,
        "max_chunk_sec": max_chunk_sec,
        "warnings": warnings,
    }


def _probe_nvidia_smi() -> dict[str, Any]:
    """Query nvidia-smi lightly so setup_models.py --check-only works without torch."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,compute_cap,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        line = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            return {}
        name = parts[0]
        vram_gb = float(parts[1]) / 1024.0
        cc_parts = parts[2].split(".")
        cc = (int(cc_parts[0]), int(cc_parts[1])) if len(cc_parts) == 2 else None
        driver = parts[3] if len(parts) >= 4 else None
        return {
            "gpu_name": name,
            "total_vram_gb": round(vram_gb, 2),
            "compute_capability": cc,
            "driver_version": driver,
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def detect_hardware_profile(
    *,
    requested_device: str = "auto",
    requested_precision: str = "auto",
    requested_batch_size: int | None = None,
) -> dict[str, Any]:
    """Detect local PyTorch/CUDA capabilities and select the safest profile."""
    try:
        import torch  # type: ignore[import-not-found]
    except ImportError:
        smi = _probe_nvidia_smi()
        profile = select_profile_from_specs(
            cuda_available=False,
            gpu_name=smi.get("gpu_name"),
            total_vram_gb=float(smi.get("total_vram_gb", 0.0)),
            compute_capability=smi.get("compute_capability"),
            bf16_supported=False,
            requested_device="cpu",
            requested_precision=requested_precision,
            requested_batch_size=requested_batch_size,
        )
        profile["torch_installed"] = False
        profile["torch_version"] = None
        profile["cuda_version"] = None
        profile["driver_version"] = smi.get("driver_version")
        profile["detected_gpu_info"] = smi or None
        return profile

    cuda_avail = bool(torch.cuda.is_available())
    gpu_name: str | None = None
    total_vram_gb = 0.0
    cc: tuple[int, int] | None = None
    bf16_ok = False
    cuda_ver = getattr(torch.version, "cuda", None)

    if cuda_avail:
        props = torch.cuda.get_device_properties(0)
        gpu_name = props.name
        total_vram_gb = props.total_memory / float(1024**3)
        cc = (int(props.major), int(props.minor))
        bf16_ok = bool(
            cc[0] >= 8 and hasattr(torch.cuda, "is_bf16_supported") and torch.cuda.is_bf16_supported()
        )

    profile = select_profile_from_specs(
        cuda_available=cuda_avail,
        gpu_name=gpu_name,
        total_vram_gb=total_vram_gb,
        compute_capability=cc,
        bf16_supported=bf16_ok,
        requested_device=requested_device,
        requested_precision=requested_precision,
        requested_batch_size=requested_batch_size,
    )
    profile["torch_installed"] = True
    profile["torch_version"] = str(torch.__version__)
    profile["cuda_version"] = str(cuda_ver) if cuda_ver else None
    return profile


def release_vram() -> None:
    """Release cached GPU VRAM cleanly between ML stages."""
    gc.collect()
    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        pass
