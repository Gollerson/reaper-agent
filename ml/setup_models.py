"""Hardware check and YourMT3+ installer (pinned cu124 for GTX 1060 sm_61 + RTX 4070 Super)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from ml.device_utils import (  # noqa: E402
    TORCH_CU124_INDEX_URL,
    TORCH_PIN_VERSION,
    TORCHAUDIO_PIN_VERSION,
    detect_hardware_profile,
)
from ml.piano_backend import (  # noqa: E402
    check_piano_bytedance_ready,
    download_piano_checkpoint,
)
from ml.yourmt3_backend import MODEL_SPECS, check_yourmt3_ready  # noqa: E402

YOURMT3_GIT_URL = "https://huggingface.co/spaces/mimbres/YourMT3"
YOURMT3_EXTRA_DEPS = [
    "huggingface-hub>=0.25.0",
    "transformers==4.45.1",
    "pytorch-lightning>=2.2.0",
    "einops>=0.7.0",
    "mido>=1.3.0",
    "librosa>=0.10.2",
    "mir_eval>=0.7",
    "deprecated>=1.2.14",
    "rotary-embedding-torch>=0.5.0",
    "pretty_midi>=0.2.10",
    "wandb>=0.16.0",
]


def _run_cmd(cmd: list[str]) -> None:
    print(f"[setup] $ {' '.join(cmd)}", file=sys.stderr, flush=True)
    subprocess.run(cmd, check=True)


def install_torch_and_deps() -> None:
    """Install PyTorch 2.6.0 (cu124) keeping Pascal sm_61 (GTX 1060) support."""
    _run_cmd(
        [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            f"torch=={TORCH_PIN_VERSION}",
            f"torchaudio=={TORCHAUDIO_PIN_VERSION}",
            "--index-url",
            TORCH_CU124_INDEX_URL,
        ]
    )
    _run_cmd(
        [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            *YOURMT3_EXTRA_DEPS,
        ]
    )


def _download_vendor_zip(vendor_dir: Path) -> None:
    import shutil
    import tempfile
    import urllib.request
    import zipfile

    zip_url = "https://github.com/mimbres/YourMT3/archive/refs/heads/main.zip"
    print(f"[setup] Falling back to ZIP download: {zip_url}", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = Path(tmpdir) / "yourmt3.zip"
        urllib.request.urlretrieve(zip_url, zip_path)
        extract_dir = Path(tmpdir) / "extracted"
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)
        roots = [p for p in extract_dir.iterdir() if p.is_dir()]
        if not roots:
            raise RuntimeError("Downloaded YourMT3 archive was empty.")
        shutil.move(str(roots[0]), str(vendor_dir))


def clone_vendor_repo(*, force: bool = False) -> Path:
    vendor_dir = ROOT_DIR / "ml" / "vendor" / "YourMT3"
    if vendor_dir.exists() and not force:
        print(f"[setup] Vendor repo already exists at {vendor_dir}", file=sys.stderr)
        return vendor_dir
    vendor_dir.parent.mkdir(parents=True, exist_ok=True)
    if vendor_dir.exists() and force:
        raise RuntimeError(
            f"Refusing to overwrite existing {vendor_dir}. Remove it manually to force re-clone."
        )
    import os
    env = os.environ.copy()
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    cmd = ["git"]
    if sys.platform == "win32":
        cmd.extend(["-c", "http.sslBackend=schannel"])
    cmd.extend(["clone", "--depth", "1", YOURMT3_GIT_URL, str(vendor_dir)])
    try:
        print(f"[setup] $ {' '.join(cmd)}", file=sys.stderr, flush=True)
        subprocess.run(cmd, check=True, env=env)
    except (subprocess.CalledProcessError, OSError) as exc:
        print(
            f"[setup] git clone failed ({exc}); using HTTPS ZIP fallback...",
            file=sys.stderr,
            flush=True,
        )
        _download_vendor_zip(vendor_dir)
    return vendor_dir


def download_checkpoints(model_variant: str) -> Path:
    from huggingface_hub import snapshot_download  # type: ignore[import-not-found]

    spec = MODEL_SPECS[model_variant]
    target_dir = ROOT_DIR / "ml" / "weights" / "yourmt3" / model_variant
    target_dir.mkdir(parents=True, exist_ok=True)
    print(
        f"[setup] Downloading checkpoints for '{model_variant}' from {spec['hf_repo']}...",
        file=sys.stderr,
        flush=True,
    )
    snapshot_download(
        repo_id=spec["hf_repo"],
        local_dir=str(target_dir),
        allow_patterns=["*.ckpt", "*.yaml", "*.json", "*.pt"],
    )
    return target_dir


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check hardware readiness or install PyTorch (cu124) + YourMT3+."
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Print JSON hardware & YourMT3+ status without installing or downloading.",
    )
    parser.add_argument(
        "--install-torch",
        action="store_true",
        help="Install pinned torch==2.6.0/torchaudio==2.6.0 (cu124) and YourMT3+ deps.",
    )
    parser.add_argument(
        "--install-piano",
        action="store_true",
        help="Install ByteDance piano_transcription_inference + download ~165 MB piano checkpoint.",
    )
    parser.add_argument(
        "--model",
        choices=sorted(MODEL_SPECS),
        default="yptf_moe",
        help="Model variant to check/download (default: yptf_moe).",
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    if args.check_only:
        hw = detect_hardware_profile()
        ymt3 = check_yourmt3_ready(ROOT_DIR, model_variant=args.model)
        piano = check_piano_bytedance_ready(ROOT_DIR)
        report = {
            "ok": True,
            "python": sys.executable,
            "hardware_profile": hw,
            "yourmt3": ymt3,
            "piano_bytedance": piano,
            "pinned_torch": {
                "torch": TORCH_PIN_VERSION,
                "torchaudio": TORCHAUDIO_PIN_VERSION,
                "index_url": TORCH_CU124_INDEX_URL,
                "note": "Pinned to cu124 so Pascal GPUs (GTX 1060, sm_61) stay supported.",
            },
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return

    if args.install_torch:
        install_torch_and_deps()

    if args.install_piano:
        _run_cmd(
            [
                "uv",
                "pip",
                "install",
                "--python",
                sys.executable,
                "piano_transcription_inference",
                "audioread",
            ]
        )
        download_piano_checkpoint(ROOT_DIR)
        if not args.install_torch:
            hw = detect_hardware_profile()
            piano = check_piano_bytedance_ready(ROOT_DIR)
            print(
                json.dumps(
                    {
                        "ok": bool(piano["ready"]),
                        "hardware_profile": hw,
                        "piano_bytedance": piano,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return

    clone_vendor_repo(force=args.force)
    download_checkpoints(args.model)

    hw = detect_hardware_profile()
    ymt3 = check_yourmt3_ready(ROOT_DIR, model_variant=args.model)
    piano = check_piano_bytedance_ready(ROOT_DIR)
    print(
        json.dumps(
            {
                "ok": bool(ymt3["ready"]),
                "hardware_profile": hw,
                "yourmt3": ymt3,
                "piano_bytedance": piano,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
