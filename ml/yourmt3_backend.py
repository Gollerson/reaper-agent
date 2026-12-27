"""YourMT3+-First backend wrapper plus lightweight `test_onset` test backend."""

from __future__ import annotations

import math
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

import numpy as np
import soundfile as sf
from scipy import signal

from bridge.midi_parser import parse_midi_file
from ml.device_utils import (
    TORCH_CU124_INDEX_URL,
    TORCH_PIN_VERSION,
    release_vram,
)

ProgressFn = Callable[[float, str], None]

MODEL_SPECS: dict[str, dict[str, Any]] = {
    "ymt3_plus": {
        "display_name": "YMT3+",
        "hf_repo": "mimbres/YourMT3",
        "approx_params": "45M",
        "recommended_min_vram_gb": 3.0,
        "checkpoint_arg": "mc13_256_all_cross_v6_xk5_amp0811_edr005_attend_c_full_plus_2psn_nl26_sb_b26r_800k",
        "relative_globs": [
            "ymt3_plus/**/*.ckpt",
            "**/*ymt3*/*.ckpt",
            "**/*.ckpt",
        ],
    },
    "yptf_moe": {
        "display_name": "YPTF.MoE+Multi (noPS)",
        "hf_repo": "mimbres/YourMT3",
        "approx_params": "80M+",
        "recommended_min_vram_gb": 6.0,
        "checkpoint_arg": "mc13_256_g4_all_v7_mt3f_sqr_rms_moe_wf4_n8k2_silu_rope_rp_b36_nops",
        "relative_globs": [
            "yptf_moe/**/*.ckpt",
            "**/*moe*/*.ckpt",
            "**/*.ckpt",
        ],
    },
}

INSTALL_HINT = (
    r"ml\.venv\Scripts\python.exe ml\setup_models.py --install-torch --model ymt3_plus"
)


class ModelNotInstalledError(RuntimeError):
    """Raised when PyTorch, YourMT3 vendor code, or checkpoints are missing."""


def _find_checkpoint(weights_dir: Path, model_variant: str) -> Path | None:
    if not weights_dir.is_dir():
        return None
    spec = MODEL_SPECS.get(model_variant, MODEL_SPECS["ymt3_plus"])
    for pattern in spec["relative_globs"]:
        matches = sorted(p for p in weights_dir.glob(pattern) if p.is_file())
        if matches:
            return matches[0]
    return None


def check_yourmt3_ready(
    root_dir: Path | str,
    model_variant: str = "ymt3_plus",
) -> dict[str, Any]:
    """Check whether PyTorch, YourMT3 vendor repo, and checkpoint files are present."""
    root = Path(root_dir)
    variant = model_variant if model_variant in MODEL_SPECS else "ymt3_plus"
    vendor_dir = root / "ml" / "vendor" / "YourMT3"
    weights_dir = root / "ml" / "weights" / "yourmt3"

    try:
        import torch  # type: ignore[import-not-found]

        torch_installed = True
        torch_version = str(torch.__version__)
        cuda_available = bool(torch.cuda.is_available())
    except ImportError:
        torch_installed = False
        torch_version = None
        cuda_available = False

    vendor_installed = (vendor_dir / "amt" / "src" / "model_helper.py").is_file()
    ckpt = _find_checkpoint(weights_dir, variant)

    missing: list[str] = []
    if not torch_installed:
        missing.append(
            f"torch=={TORCH_PIN_VERSION} ({TORCH_CU124_INDEX_URL})"
        )
    if not vendor_installed:
        missing.append(f"YourMT3 vendor repo ({vendor_dir})")
    if ckpt is None:
        missing.append(f"YourMT3 checkpoint for '{variant}' in {weights_dir}")

    return {
        "ready": (len(missing) == 0),
        "model_variant": variant,
        "torch_installed": torch_installed,
        "torch_version": torch_version,
        "cuda_available": cuda_available,
        "vendor_installed": vendor_installed,
        "vendor_dir": str(vendor_dir),
        "weights_dir": str(weights_dir),
        "checkpoint_found": ckpt is not None,
        "checkpoint_path": str(ckpt) if ckpt else None,
        "missing": missing,
        "install_command": INSTALL_HINT,
    }


def _filter_by_instrument_type(
    parsed: dict[str, Any],
    instrument_type: str,
) -> dict[str, Any]:
    """Filter YourMT3 multi-track MIDI output to match requested instrument_type."""
    inst = (instrument_type or "poly_multi").strip().lower()
    notes = list(parsed.get("notes", []))
    ccs = list(parsed.get("ccs", []))
    pbs = list(parsed.get("pitch_bends", []))

    if inst == "drums":
        drum_notes = [n for n in notes if int(n.get("channel", 0)) == 9]
        # Fall back to all notes if upstream already remapped onto ch 0.
        filtered_notes = drum_notes if drum_notes else notes
        return {
            "notes": filtered_notes,
            "ccs": [],
            "pitch_bends": [],
        }

    non_drum_notes = [n for n in notes if int(n.get("channel", 0)) != 9]
    if inst == "monophonic_lead" and non_drum_notes:
        # Keep highest-pitch skyline note when multiple notes start near-simultaneously.
        sorted_notes = sorted(
            non_drum_notes,
            key=lambda n: (float(n["start_sec"]), -int(n["pitch"])),
        )
        mono: list[dict[str, Any]] = []
        for n in sorted_notes:
            if mono and abs(float(n["start_sec"]) - float(mono[-1]["start_sec"])) < 0.025:
                if int(n["pitch"]) > int(mono[-1]["pitch"]):
                    mono[-1] = n
            else:
                mono.append(n)
        return {"notes": mono, "ccs": ccs, "pitch_bends": pbs}

    return {
        "notes": non_drum_notes if non_drum_notes else notes,
        "ccs": ccs,
        "pitch_bends": pbs,
    }


def transcribe_with_yourmt3(
    audio_path: Path | str,
    *,
    root_dir: Path | str,
    instrument_type: str = "poly_multi",
    model_variant: str = "auto",
    hardware_profile: dict[str, Any],
    progress_cb: ProgressFn | None = None,
) -> dict[str, Any]:
    """Run local YourMT3+ inference (GTX 1060 sm_61 & RTX 4070 Super compatible)."""
    chosen_variant = (
        hardware_profile.get("recommended_model", "ymt3_plus")
        if model_variant in (None, "", "auto")
        else str(model_variant).strip().lower()
    )
    if chosen_variant not in MODEL_SPECS:
        raise ValueError(
            f"Unsupported YourMT3 model variant '{chosen_variant}'. "
            f"Expected one of: {sorted(MODEL_SPECS)}."
        )

    status = check_yourmt3_ready(root_dir, chosen_variant)
    if not status["ready"]:
        missing_str = ", ".join(status["missing"])
        raise ModelNotInstalledError(
            f"YourMT3+ is not installed ({missing_str}). "
            f"Run: {status['install_command']}"
        )

    import torch  # type: ignore[import-not-found]
    import torchaudio  # type: ignore[import-not-found]

    src_dir = Path(status["vendor_dir"]) / "amt" / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    if progress_cb:
        progress_cb(0.15, f"Loading {MODEL_SPECS[chosen_variant]['display_name']}...")

    device_str = str(hardware_profile.get("device", "cpu"))
    precision = str(hardware_profile.get("precision", "fp32"))
    batch_size = max(1, int(hardware_profile.get("batch_size", 1)))
    if device_str == "cuda" and not torch.cuda.is_available():
        device_str = "cpu"
        precision = "fp32"
        batch_size = 1

    # Import upstream YourMT3 helpers lazily after vendor path registration
    from model_helper import load_model_checkpoint  # type: ignore[import-not-found]
    from utils.note2event import mix_notes  # type: ignore[import-not-found]
    from utils.event2midi import note_events_to_midi  # type: ignore[import-not-found]
    from utils.audio import slice_padded_array  # type: ignore[import-not-found]

    model = None
    try:
        ckpt_path = Path(status["checkpoint_path"])
        args = ["-p", str(ckpt_path), "-d", device_str]
        model = load_model_checkpoint(args=args, device=device_str)
        model.eval()

        if progress_cb:
            progress_cb(0.35, "Preparing audio tensor...")

        waveform, sr = torchaudio.load(str(audio_path))
        if waveform.shape[0] > 1:
            waveform = torch.mean(waveform, dim=0, keepdim=True)
        model_sr = int(getattr(model, "sample_rate", 16000))
        if sr != model_sr:
            waveform = torchaudio.functional.resample(waveform, sr, model_sr)

        audio_np = waveform.squeeze(0).numpy()
        seg_len = int(getattr(model, "segment_len", model_sr * 2.048))
        frames = slice_padded_array(audio_np, seg_len, seg_len)
        total_frames = len(frames)

        amp_dtype = torch.float32
        use_amp = False
        if device_str == "cuda":
            if precision == "bf16":
                amp_dtype = torch.bfloat16
                use_amp = True
            elif precision == "fp16":
                amp_dtype = torch.float16
                use_amp = True

        def _infer_chunks(run_device: str, run_bs: int, run_amp: bool) -> list[Any]:
            preds: list[Any] = []
            with torch.inference_mode():
                for start in range(0, total_frames, run_bs):
                    batch_arr = np.stack(frames[start : start + run_bs], axis=0)
                    batch_t = torch.from_numpy(batch_arr).unsqueeze(1).to(run_device)
                    if run_amp and run_device == "cuda":
                        with torch.autocast(device_type="cuda", dtype=amp_dtype):
                            out = model.inference_file(bsz=batch_t.shape[0], audio_segments=batch_t)
                    else:
                        out = model.inference_file(bsz=batch_t.shape[0], audio_segments=batch_t)
                    preds.extend(out)
                    if progress_cb:
                        frac = 0.35 + 0.50 * min(1.0, (start + run_bs) / max(1, total_frames))
                        progress_cb(frac, f"Transcribing chunk {min(start + run_bs, total_frames)}/{total_frames}")
            return preds

        try:
            preds = _infer_chunks(device_str, batch_size, use_amp)
        except RuntimeError as exc:
            if "out of memory" in str(exc).lower() and device_str == "cuda":
                release_vram()
                if batch_size > 1:
                    if progress_cb:
                        progress_cb(0.40, "CUDA OOM: retrying with batch_size=1...")
                    preds = _infer_chunks("cuda", 1, use_amp)
                else:
                    if progress_cb:
                        progress_cb(0.40, "CUDA OOM: falling back to CPU...")
                    model = model.to("cpu")
                    device_str = "cpu"
                    precision = "fp32"
                    preds = _infer_chunks("cpu", 1, False)
            else:
                raise

        with tempfile.TemporaryDirectory() as tmpdir:
            raw_mid = Path(tmpdir) / "yourmt3_raw.mid"
            start_times = [
                (i * seg_len) / float(model_sr) for i in range(len(preds))
            ]
            notes_raw = mix_notes(preds, start_times)
            note_events_to_midi(notes_raw, str(raw_mid))
            parsed = parse_midi_file(raw_mid)

        filtered = _filter_by_instrument_type(parsed, instrument_type)
        filtered["model_variant"] = chosen_variant
        filtered["device_used"] = device_str
        filtered["precision_used"] = precision
        return filtered
    finally:
        if model is not None:
            del model
        release_vram()


# ---------------------------------------------------------------------------
# Lightweight deterministic test backend (explicit opt-in: backend="test_onset")
# ---------------------------------------------------------------------------

def _estimate_pitch_autocorr(segment: np.ndarray, sample_rate: int) -> int:
    """Estimate MIDI pitch via Hann-windowed normalized autocorrelation."""
    n = segment.shape[0]
    if n < 64:
        return 60
    centered = segment - np.mean(segment)
    windowed = centered * np.hanning(n)
    corr = signal.correlate(windowed, windowed, mode="full")[n - 1 :]
    if corr[0] <= 1e-12:
        return 60

    min_lag = max(1, int(sample_rate / 1600.0))  # ~1600 Hz
    max_lag = min(n - 1, int(sample_rate / 65.0))  # ~65 Hz
    if max_lag <= min_lag + 2:
        return 60

    search = corr[min_lag : max_lag + 1]
    peak_offset = int(np.argmax(search))
    lag = min_lag + peak_offset

    # Parabolic interpolation for sub-sample frequency precision
    if 0 < lag < (n - 1):
        y0, y1, y2 = corr[lag - 1], corr[lag], corr[lag + 1]
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-12:
            lag_refined = lag + 0.5 * (y0 - y2) / denom
        else:
            lag_refined = float(lag)
    else:
        lag_refined = float(lag)

    freq = sample_rate / max(1.0, lag_refined)
    midi = int(round(69.0 + 12.0 * math.log2(max(20.0, freq) / 440.0)))
    return max(24, min(108, midi))


def _estimate_drum_pitch(segment: np.ndarray, sample_rate: int) -> int:
    """Classify a drum transient roughly into GM kick/snare/hi-hat by spectral centroid."""
    n = min(2048, segment.shape[0])
    if n < 32:
        return 36
    mag = np.abs(np.fft.rfft(segment[:n] * np.hanning(n)))
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    denom = float(np.sum(mag))
    centroid = float(np.sum(freqs * mag) / denom) if denom > 1e-12 else 0.0
    if centroid < 350.0:
        return 36  # GM Kick
    if centroid < 2200.0:
        return 38  # GM Snare
    return 42  # GM Closed Hi-Hat


def transcribe_test_onset(
    audio_path: Path | str,
    *,
    instrument_type: str = "poly_multi",
    progress_cb: ProgressFn | None = None,
) -> dict[str, Any]:
    """Deterministic spectral-energy onset + pitch estimator for offline tests ONLY."""
    if progress_cb:
        progress_cb(0.2, "Running lightweight test_onset backend...")

    audio, sr = sf.read(str(audio_path), dtype="float64", always_2d=True)
    mono = np.mean(audio, axis=1)
    n_samples = mono.shape[0]
    if n_samples == 0:
        return {
            "notes": [],
            "ccs": [],
            "pitch_bends": [],
            "model_variant": "test_onset",
            "device_used": "cpu",
            "precision_used": "fp64",
        }

    hop = max(1, int(round(0.010 * sr)))  # 10 ms frames
    n_frames = n_samples // hop
    if n_frames < 3:
        return {
            "notes": [],
            "ccs": [],
            "pitch_bends": [],
            "model_variant": "test_onset",
            "device_used": "cpu",
            "precision_used": "fp64",
        }

    framed = mono[: n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(framed * framed, axis=1))
    peak_rms = float(np.max(rms))
    if peak_rms <= 1e-5:
        return {
            "notes": [],
            "ccs": [],
            "pitch_bends": [],
            "model_variant": "test_onset",
            "device_used": "cpu",
            "precision_used": "fp64",
        }

    thresh = max(peak_rms * 0.12, 1e-3)
    active = rms >= thresh

    # Find contiguous active segments (allow brief 1-frame dips)
    segments: list[tuple[int, int]] = []
    start_idx: int | None = None
    for i, flag in enumerate(active):
        if flag and start_idx is None:
            start_idx = i
        elif not flag and start_idx is not None:
            if i - start_idx >= 3:  # >= 30 ms
                segments.append((start_idx, i))
            start_idx = None
    if start_idx is not None and (n_frames - start_idx) >= 3:
        segments.append((start_idx, n_frames))

    is_drums = (instrument_type or "").strip().lower() == "drums"
    notes: list[dict[str, Any]] = []
    for idx, (f0, f1) in enumerate(segments):
        s0 = f0 * hop
        s1 = f1 * hop
        seg = mono[s0:s1]
        seg_rms = float(np.sqrt(np.mean(seg * seg)))
        vel = int(round(40.0 + 80.0 * min(1.0, seg_rms / peak_rms)))
        vel = max(1, min(127, vel))
        pitch = (
            _estimate_drum_pitch(seg, sr)
            if is_drums
            else _estimate_pitch_autocorr(seg, sr)
        )
        notes.append(
            {
                "start_sec": round(s0 / float(sr), 6),
                "end_sec": round(s1 / float(sr), 6),
                "pitch": pitch,
                "velocity": vel,
                "channel": 9 if is_drums else 0,
            }
        )
        if progress_cb:
            progress_cb(
                0.2 + 0.7 * ((idx + 1) / max(1, len(segments))),
                f"Detected {idx + 1}/{len(segments)} note(s)",
            )

    return {
        "notes": notes,
        "ccs": [],
        "pitch_bends": [],
        "model_variant": "test_onset",
        "device_used": "cpu",
        "precision_used": "fp64",
    }
