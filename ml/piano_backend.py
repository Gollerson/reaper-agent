"""Specialized high-resolution piano transcription backend (ByteDance Kong et al.).

Provides continuous per-note velocity (1-127) and sustain pedal (CC64) detection,
far exceeding YourMT3+ on solo/exposed piano stems while using <1.5 GB VRAM.
"""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Callable

import numpy as np
import soundfile as sf

from bridge.midi_parser import parse_midi_file
from ml.device_utils import release_vram
from ml.yourmt3_backend import ModelNotInstalledError

ProgressFn = Callable[[float, str], None]

PIANO_CHECKPOINT_URL = (
    "https://zenodo.org/record/4034264/files/"
    "CRNN_note_F1%3D0.9677_pedal_F1%3D0.9186.pth?download=1"
)
PIANO_CHECKPOINT_FILENAME = "note_F1=0.9677_pedal_F1=0.9186.pth"
PIANO_MIN_BYTES = 150_000_000  # ~165 MB checkpoint
PIANO_SAMPLE_RATE = 16000
PIANO_INSTALL_HINT = (
    r"ml\.venv\Scripts\python.exe ml\setup_models.py --install-piano"
)


def get_piano_checkpoint_path(root_dir: Path | str) -> Path:
    return Path(root_dir) / "ml" / "weights" / "piano_bytedance" / PIANO_CHECKPOINT_FILENAME


def check_piano_bytedance_ready(root_dir: Path | str) -> dict[str, Any]:
    """Check whether PyTorch, piano_transcription_inference, and checkpoint are ready."""
    ckpt = get_piano_checkpoint_path(root_dir)
    try:
        import torch  # type: ignore[import-not-found]

        torch_installed = True
        cuda_available = bool(torch.cuda.is_available())
    except ImportError:
        torch_installed = False
        cuda_available = False

    try:
        import piano_transcription_inference  # noqa: F401  # type: ignore[import-not-found]

        pkg_installed = True
    except ImportError:
        pkg_installed = False

    ckpt_ok = ckpt.is_file() and ckpt.stat().st_size >= PIANO_MIN_BYTES
    missing: list[str] = []
    if not torch_installed:
        missing.append("torch==2.6.0 (cu124)")
    if not pkg_installed:
        missing.append("piano_transcription_inference + audioread")
    if not ckpt_ok:
        missing.append(f"ByteDance piano checkpoint ({ckpt})")

    return {
        "ready": len(missing) == 0,
        "torch_installed": torch_installed,
        "cuda_available": cuda_available,
        "package_installed": pkg_installed,
        "checkpoint_found": ckpt_ok,
        "checkpoint_path": str(ckpt) if ckpt_ok else None,
        "missing": missing,
        "install_command": PIANO_INSTALL_HINT,
    }


def download_piano_checkpoint(root_dir: Path | str) -> Path:
    """Download the ~165 MB ByteDance Note+Pedal checkpoint cleanly (no wget required)."""
    ckpt = get_piano_checkpoint_path(root_dir)
    if ckpt.is_file() and ckpt.stat().st_size >= PIANO_MIN_BYTES:
        print(f"[setup] ByteDance piano checkpoint already present: {ckpt}", file=sys.stderr)
        return ckpt

    ckpt.parent.mkdir(parents=True, exist_ok=True)
    tmp_part = ckpt.with_suffix(".pth.part")
    print(
        f"[setup] Downloading ByteDance piano checkpoint (~165 MB) -> {ckpt}",
        file=sys.stderr,
        flush=True,
    )

    def _reporthook(block_num: int, block_size: int, total_size: int) -> None:
        if total_size > 0 and block_num % 250 == 0:
            pct = min(100.0, (block_num * block_size / total_size) * 100.0)
            print(f"[setup] piano checkpoint: {pct:5.1f}%", file=sys.stderr, flush=True)

    urllib.request.urlretrieve(PIANO_CHECKPOINT_URL, str(tmp_part), reporthook=_reporthook)
    if tmp_part.stat().st_size < PIANO_MIN_BYTES:
        tmp_part.unlink(missing_ok=True)
        raise RuntimeError("Downloaded ByteDance piano checkpoint is incomplete.")
    tmp_part.replace(ckpt)
    print(f"[setup] ByteDance piano checkpoint ready: {ckpt}", file=sys.stderr, flush=True)
    return ckpt


def _load_mono_16k(audio_path: Path) -> np.ndarray:
    """Load audio via soundfile and resample to 16 kHz mono float32 (no ffmpeg needed)."""
    import torch  # type: ignore[import-not-found]
    import torchaudio  # type: ignore[import-not-found]

    data, sr = sf.read(str(audio_path), dtype="float32", always_2d=True)
    mono = np.mean(data, axis=1).astype(np.float32)
    # Gentle peak normalization for quiet piano recordings so soft notes aren't missed
    peak = float(np.max(np.abs(mono))) if mono.size else 0.0
    if 1e-5 < peak < 0.5:
        mono = mono * (0.85 / peak)

    if int(sr) != PIANO_SAMPLE_RATE:
        t = torch.from_numpy(mono).unsqueeze(0)
        t = torchaudio.functional.resample(t, int(sr), PIANO_SAMPLE_RATE)
        mono = t.squeeze(0).numpy().astype(np.float32)
    return mono


def transcribe_with_piano_bytedance(
    audio_path: Path | str,
    *,
    root_dir: Path | str,
    hardware_profile: dict[str, Any],
    onset_threshold: float = 0.3,
    frame_threshold: float = 0.1,
    pedal_offset_threshold: float = 0.2,
    progress_cb: ProgressFn | None = None,
) -> dict[str, Any]:
    """Run ByteDance High-Resolution Piano Transcription (notes + velocity + CC64 pedal)."""
    status = check_piano_bytedance_ready(root_dir)
    if not status["ready"]:
        missing_str = ", ".join(status["missing"])
        raise ModelNotInstalledError(
            f"ByteDance piano model is not installed ({missing_str}). "
            f"Run: {status['install_command']}"
        )

    import torch  # type: ignore[import-not-found]

    device_str = str(hardware_profile.get("device", "cpu"))
    if device_str == "cuda" and not torch.cuda.is_available():
        device_str = "cpu"

    if progress_cb:
        progress_cb(0.15, "Loading ByteDance High-Res Piano (Note + Pedal)...")

    # Prevent matplotlib font-cache permission issues in sandboxed environments
    os.environ.setdefault("MPLCONFIGDIR", tempfile.gettempdir())

    with contextlib.redirect_stdout(sys.stderr):
        from piano_transcription_inference import (  # type: ignore[import-not-found]
            PianoTranscription,
        )

    audio_16k = _load_mono_16k(Path(audio_path).resolve())
    ckpt_path = str(status["checkpoint_path"])

    def _run_on_device(run_dev: str) -> dict[str, Any]:
        orig_torch_load = torch.load

        def _compat_torch_load(*args: Any, **kwargs: Any) -> Any:
            kwargs.setdefault("weights_only", False)
            return orig_torch_load(*args, **kwargs)

        transcriptor = None
        try:
            torch.load = _compat_torch_load  # type: ignore[assignment]
            with contextlib.redirect_stdout(sys.stderr):
                transcriptor = PianoTranscription(
                    model_type="Note_pedal",
                    checkpoint_path=ckpt_path,
                    device=run_dev,
                )
        finally:
            torch.load = orig_torch_load  # type: ignore[assignment]

        transcriptor.onset_threshold = float(onset_threshold)
        transcriptor.frame_threshold = float(frame_threshold)
        transcriptor.pedal_offset_threshold = float(pedal_offset_threshold)

        if progress_cb:
            progress_cb(0.45, f"Transcribing piano notes, velocities & CC64 pedal on {run_dev}...")

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                raw_mid = Path(tmpdir) / "piano_bytedance.mid"
                with contextlib.redirect_stdout(sys.stderr):
                    transcriptor.transcribe(audio_16k, str(raw_mid))
                parsed = parse_midi_file(raw_mid)
            return parsed
        finally:
            if transcriptor is not None:
                del transcriptor
            release_vram()

    try:
        parsed = _run_on_device(device_str)
    except RuntimeError as exc:
        if "out of memory" in str(exc).lower() and device_str == "cuda":
            release_vram()
            if progress_cb:
                progress_cb(0.40, "CUDA OOM: retrying ByteDance piano on CPU...")
            device_str = "cpu"
            parsed = _run_on_device("cpu")
        else:
            raise

    return {
        "notes": list(parsed.get("notes", [])),
        "ccs": list(parsed.get("ccs", [])),
        "pitch_bends": list(parsed.get("pitch_bends", [])),
        "model_variant": "bytedance_note_pedal",
        "device_used": device_str,
        "precision_used": "fp32",
    }
