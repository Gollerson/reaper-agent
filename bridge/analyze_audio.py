"""Deterministic CPU audio analysis & loudness-matched A/B diff engine (Phase 3).

Implements ITU-R BS.1770-4 / EBU R128 integrated loudness (LUFS), EBU Tech 3342
short-term Loudness Range (LRA), 4x oversampled True Peak (dBTP), loudness-matched
spectral band energies, dynamics, pause noise-floor, transient tail-to-body ratio,
Mid/Side balance, and stereo phase correlation using pure numpy/scipy/soundfile.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scipy import signal

EPS = 1e-12
REFERENCE_LOUDNESS_LUFS = -18.0
REFERENCE_RMS_DBFS = -18.0

SPECTRAL_BANDS_HZ: list[tuple[str, float, float]] = [
    ("sub", 20.0, 60.0),
    ("low_mid", 60.0, 250.0),
    ("mid", 250.0, 2000.0),
    ("presence", 2000.0, 5000.0),
    ("sibilance", 5000.0, 9000.0),
    ("air", 9000.0, 20000.0),
]


def _round_opt(val: float | None, digits: int = 3) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    return round(float(val), digits)


def _design_k_weighting_filters(
    sample_rate: float,
) -> tuple[tuple[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]:
    """ITU-R BS.1770-4 two-stage K-weighting biquad coefficients for arbitrary Fs."""
    # Stage 1: Acoustic head-effect high shelf (+4 dB around 1681.97 Hz)
    f0 = 1681.9744509555319
    g_db = 3.99984385397
    q = 0.7071752369554193
    k = math.tan(math.pi * f0 / sample_rate)
    vh = 10.0 ** (g_db / 20.0)
    vb = vh ** 0.499666774155
    a0 = 1.0 + k / q + k * k
    b1 = np.array(
        [
            (vh + vb * k / q + k * k) / a0,
            2.0 * (k * k - vh) / a0,
            (vh - vb * k / q + k * k) / a0,
        ],
        dtype=np.float64,
    )
    a1 = np.array(
        [
            1.0,
            2.0 * (k * k - 1.0) / a0,
            (1.0 - k / q + k * k) / a0,
        ],
        dtype=np.float64,
    )

    # Stage 2: Revised Low-frequency B-weighting (RLB) 2nd-order high-pass (~38.13 Hz)
    f0_hp = 38.13547087613982
    q_hp = 0.5003270373253953
    k_hp = math.tan(math.pi * f0_hp / sample_rate)
    denom = 1.0 + k_hp / q_hp + k_hp * k_hp
    b2 = np.array([1.0, -2.0, 1.0], dtype=np.float64) / denom
    a2 = np.array(
        [
            1.0,
            2.0 * (k_hp * k_hp - 1.0) / denom,
            (1.0 - k_hp / q_hp + k_hp * k_hp) / denom,
        ],
        dtype=np.float64,
    )
    return (b1, a1), (b2, a2)


def _apply_k_weighting(audio: np.ndarray, sample_rate: float) -> np.ndarray:
    """Apply BS.1770-4 K-weighting along axis 0 for audio shape (samples, channels)."""
    (b1, a1), (b2, a2) = _design_k_weighting_filters(sample_rate)
    y = signal.lfilter(b1, a1, audio, axis=0)
    y = signal.lfilter(b2, a2, y, axis=0)
    return y


def _sliding_block_energies(
    k_weighted: np.ndarray,
    sample_rate: int,
    window_sec: float,
    hop_sec: float,
) -> np.ndarray:
    """Return summed channel mean-square energies z_i for each sliding window."""
    n_samples = k_weighted.shape[0]
    win = int(round(window_sec * sample_rate))
    hop = max(1, int(round(hop_sec * sample_rate)))
    if win <= 0 or n_samples < win:
        return np.empty(0, dtype=np.float64)

    # Channel weights: 1.0 for mono/stereo (L, R)
    sq_sum = np.sum(k_weighted * k_weighted, axis=1, dtype=np.float64)
    csum = np.empty(n_samples + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(sq_sum, out=csum[1:])

    starts = np.arange(0, n_samples - win + 1, hop)
    window_means = (csum[starts + win] - csum[starts]) / float(win)
    return window_means


def _compute_lufs_and_lra(
    audio: np.ndarray,
    sample_rate: int,
) -> dict[str, Any]:
    """Compute EBU R128 integrated LUFS (400 ms blocks) and short-term LRA (3 s blocks)."""
    k_weighted = _apply_k_weighting(audio, float(sample_rate))

    # Integrated loudness: 400 ms window, 100 ms hop, -70 LUFS abs gate, -10 LU rel gate
    z_int = _sliding_block_energies(k_weighted, sample_rate, 0.4, 0.1)
    integrated_lufs: float | None = None
    lufs_valid = False
    lufs_reason: str | None = None

    if z_int.size == 0:
        lufs_reason = "clip_shorter_than_400ms"
    else:
        l_blocks = -0.691 + 10.0 * np.log10(np.maximum(z_int, EPS))
        abs_mask = l_blocks > -70.0
        if not np.any(abs_mask):
            lufs_reason = "below_absolute_gate_minus70_lufs"
        else:
            ungated_mean = float(np.mean(z_int[abs_mask]))
            rel_thresh = -0.691 + 10.0 * math.log10(max(ungated_mean, EPS)) - 10.0
            rel_mask = abs_mask & (l_blocks > rel_thresh)
            if not np.any(rel_mask):
                lufs_reason = "no_blocks_above_relative_gate"
            else:
                gated_mean = float(np.mean(z_int[rel_mask]))
                integrated_lufs = -0.691 + 10.0 * math.log10(max(gated_mean, EPS))
                lufs_valid = True

    # Short-term LRA (EBU Tech 3342): 3.0 s window, 100 ms hop, -70 LUFS abs, -20 LU rel
    z_st = _sliding_block_energies(k_weighted, sample_rate, 3.0, 0.1)
    lra_lu: float | None = None
    lra_valid = False
    lra_reason: str | None = None

    if z_st.size < 2:
        lra_reason = "clip_shorter_than_3s_for_lra"
    else:
        l_st = -0.691 + 10.0 * np.log10(np.maximum(z_st, EPS))
        abs_mask = l_st > -70.0
        if np.count_nonzero(abs_mask) < 2:
            lra_reason = "insufficient_blocks_above_minus70_lufs"
        else:
            st_mean = float(np.mean(z_st[abs_mask]))
            rel_thresh = -0.691 + 10.0 * math.log10(max(st_mean, EPS)) - 20.0
            rel_mask = abs_mask & (l_st > rel_thresh)
            if np.count_nonzero(rel_mask) < 2:
                lra_reason = "insufficient_gated_short_term_blocks"
            else:
                gated_st = l_st[rel_mask]
                p10 = float(np.percentile(gated_st, 10.0))
                p95 = float(np.percentile(gated_st, 95.0))
                lra_lu = max(0.0, p95 - p10)
                lra_valid = True

    return {
        "integrated_lufs": _round_opt(integrated_lufs, 3),
        "lufs_valid": lufs_valid,
        "lufs_reason": lufs_reason,
        "short_term_lra_lu": _round_opt(lra_lu, 3),
        "lra_valid": lra_valid,
        "lra_reason": lra_reason,
    }


def _compute_true_peak_dbtp(audio: np.ndarray) -> float:
    """ITU-R BS.1770-4 style 4x oversampled True Peak in dBTP."""
    if audio.shape[0] == 0:
        return -150.0
    if audio.shape[0] < 16:
        peak = float(np.max(np.abs(audio)))
    else:
        upsampled = signal.resample_poly(audio, up=4, down=1, axis=0)
        peak = float(np.max(np.abs(upsampled)))
    if peak <= EPS:
        return -150.0
    return 20.0 * math.log10(peak)


def _compute_loudness_matched_spectrum(
    audio: np.ndarray,
    sample_rate: int,
    integrated_lufs: float | None,
    rms_dbfs: float,
) -> tuple[dict[str, float | None], str]:
    """Compute Welch PSD band energies normalized to a fixed target loudness."""
    if integrated_lufs is not None and math.isfinite(integrated_lufs):
        gain_db = REFERENCE_LOUDNESS_LUFS - integrated_lufs
        norm_basis = f"lufs_{REFERENCE_LOUDNESS_LUFS:.0f}"
    elif rms_dbfs > -120.0:
        gain_db = REFERENCE_RMS_DBFS - rms_dbfs
        norm_basis = f"rms_{REFERENCE_RMS_DBFS:.0f}"
    else:
        return {name: None for name, _, _ in SPECTRAL_BANDS_HZ}, "silent"

    gain_lin = 10.0 ** (gain_db / 20.0)
    norm_audio = audio * gain_lin

    n_samples = norm_audio.shape[0]
    nperseg = min(4096, n_samples)
    if nperseg < 64:
        return {name: None for name, _, _ in SPECTRAL_BANDS_HZ}, "too_short"

    # Average power spectrum across channels (avoids mono cancellation artifacts)
    psd_accum: np.ndarray | None = None
    freqs: np.ndarray | None = None
    for ch in range(norm_audio.shape[1]):
        f, pxx = signal.welch(
            norm_audio[:, ch],
            fs=sample_rate,
            window="hann",
            nperseg=nperseg,
            noverlap=nperseg // 2,
            scaling="spectrum",
        )
        freqs = f
        psd_accum = pxx if psd_accum is None else (psd_accum + pxx)

    assert freqs is not None and psd_accum is not None
    psd_mean = psd_accum / float(norm_audio.shape[1])
    nyquist = sample_rate * 0.5

    bands: dict[str, float | None] = {}
    for name, f_lo, f_hi in SPECTRAL_BANDS_HZ:
        hi = min(f_hi, nyquist)
        if f_lo >= hi:
            bands[name] = None
            continue
        mask = (freqs >= f_lo) & (freqs < hi)
        if not np.any(mask):
            bands[name] = None
            continue
        band_power = float(np.sum(psd_mean[mask]))
        bands[name] = _round_opt(10.0 * math.log10(max(band_power, EPS)), 3)

    return bands, norm_basis


def _compute_noise_floor(
    mono_power_env: np.ndarray,
    sample_rate: int,
) -> tuple[float | None, bool, str | None, int]:
    """Estimate noise floor in pauses from 50 ms frames (25 ms hop)."""
    win = max(1, int(round(0.050 * sample_rate)))
    hop = max(1, int(round(0.025 * sample_rate)))
    n = mono_power_env.shape[0]
    if n < win * 6:
        return None, False, "clip_too_short_for_pause_detection", 0

    csum = np.empty(n + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(mono_power_env, out=csum[1:])
    starts = np.arange(0, n - win + 1, hop)
    frame_rms_db = 10.0 * np.log10(
        np.maximum((csum[starts + win] - csum[starts]) / float(win), EPS)
    )

    p10 = float(np.percentile(frame_rms_db, 10.0))
    p90 = float(np.percentile(frame_rms_db, 90.0))
    if (p90 - p10) < 12.0:
        return None, False, "no_clear_pauses_continuous_signal", 0

    # Pause frames: at least 18 dB quieter than active p90 level
    pause_mask = frame_rms_db <= (p90 - 18.0)
    pause_count = int(np.count_nonzero(pause_mask))
    if pause_count < 4:
        return None, False, "insufficient_pause_frames", pause_count

    noise_floor = float(np.median(frame_rms_db[pause_mask]))
    return _round_opt(noise_floor, 3), True, None, pause_count


def _compute_tail_to_body(
    mono_power_env: np.ndarray,
    sample_rate: int,
) -> tuple[float | None, bool, str | None, int]:
    """Estimate reverb/decay tail-to-body ratio (dB) after clear transients."""
    hop = max(1, int(round(0.010 * sample_rate)))  # 10 ms resolution
    n_frames = mono_power_env.shape[0] // hop
    if n_frames < 40:  # < 400 ms
        return None, False, "clip_too_short_for_tail_analysis", 0

    trimmed = mono_power_env[: n_frames * hop].reshape(n_frames, hop)
    env_db = 10.0 * np.log10(np.maximum(np.mean(trimmed, axis=1), EPS))

    p25 = float(np.percentile(env_db, 25.0))
    p90 = float(np.percentile(env_db, 90.0))
    if (p90 - p25) < 6.0:
        return None, False, "no_distinct_transients", 0

    # Find local peaks at least 150 ms apart with >= 4 dB prominence
    peaks, _ = signal.find_peaks(
        env_db,
        height=p25 + 0.5 * (p90 - p25),
        prominence=4.0,
        distance=15,  # 150 ms
    )

    ratios_db: list[float] = []
    for pk in peaks:
        # Need room for body [pk-2, pk+6] and tail [pk+8, pk+28] (in 10 ms frames)
        if pk < 2 or (pk + 28) >= n_frames:
            continue
        body_slice = trimmed[pk - 2 : pk + 6]
        tail_slice = trimmed[pk + 8 : pk + 28]
        # Reject if another strong transient occurs inside the tail window
        if np.max(env_db[pk + 8 : pk + 28]) >= (env_db[pk] - 1.5):
            continue
        body_power = float(np.mean(body_slice))
        tail_power = float(np.mean(tail_slice))
        if body_power <= EPS:
            continue
        ratios_db.append(10.0 * math.log10(max(tail_power, EPS) / body_power))

    if len(ratios_db) < 2:
        return None, False, "fewer_than_2_isolated_transients", len(ratios_db)

    return _round_opt(float(np.median(ratios_db)), 3), True, None, len(ratios_db)


def _compute_stereo_metrics(audio: np.ndarray) -> dict[str, Any]:
    """Compute Mid/Side balance and phase correlation (-1..+1)."""
    channels = audio.shape[1]
    if channels == 1:
        return {
            "channels": 1,
            "is_mono": True,
            "mid_side_ratio_db": None,
            "side_to_mid_db": None,
            "stereo_width_ratio": 0.0,
            "phase_correlation": 1.0,
            "mono_compatibility_warning": False,
        }

    left = audio[:, 0]
    right = audio[:, 1]
    mid = 0.5 * (left + right)
    side = 0.5 * (left - right)

    rms_mid = float(np.sqrt(np.mean(mid * mid)))
    rms_side = float(np.sqrt(np.mean(side * side)))
    denom_corr = math.sqrt(
        float(np.sum(left * left)) * float(np.sum(right * right))
    )
    if denom_corr <= EPS:
        corr = 0.0
    else:
        corr = max(-1.0, min(1.0, float(np.sum(left * right)) / denom_corr))

    if rms_mid <= EPS and rms_side <= EPS:
        mid_side_db: float | None = None
        side_to_mid_db: float | None = None
        width_ratio = 0.0
    else:
        side_to_mid_db = 20.0 * math.log10(max(rms_side, EPS) / max(rms_mid, EPS))
        mid_side_db = -side_to_mid_db
        width_ratio = rms_side / (rms_mid + rms_side + EPS)

    return {
        "channels": channels,
        "is_mono": False,
        "mid_side_ratio_db": _round_opt(mid_side_db, 3),
        "side_to_mid_db": _round_opt(side_to_mid_db, 3),
        "stereo_width_ratio": _round_opt(width_ratio, 4),
        "phase_correlation": _round_opt(corr, 4),
        "mono_compatibility_warning": bool(corr < 0.0),
    }


def analyze_wav(path: Path | str) -> dict[str, Any]:
    """Analyze a single WAV/FLAC file and return structured acoustic metrics."""
    wav_path = Path(path)
    if not wav_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {wav_path}")

    audio, sample_rate = sf.read(str(wav_path), dtype="float64", always_2d=True)
    n_samples, n_channels = audio.shape
    duration_sec = n_samples / float(sample_rate) if sample_rate > 0 else 0.0

    if n_samples == 0:
        raise ValueError(f"Audio file is empty: {wav_path}")

    # Trim extra channels beyond stereo if multichannel, keep 1 or 2 channels
    if n_channels > 2:
        audio = audio[:, :2]
        n_channels = 2

    sample_peak = float(np.max(np.abs(audio)))
    sample_peak_dbfs = (
        20.0 * math.log10(sample_peak) if sample_peak > EPS else -150.0
    )
    clipping_overs = int(np.count_nonzero(np.abs(audio) >= 0.9999))
    true_peak_dbtp = _compute_true_peak_dbtp(audio)

    mean_power = float(np.mean(audio * audio))
    rms_dbfs = 10.0 * math.log10(mean_power) if mean_power > EPS else -150.0
    crest_factor_db = (
        max(0.0, sample_peak_dbfs - rms_dbfs) if rms_dbfs > -149.0 else 0.0
    )
    peak_to_rms_ratio = 10.0 ** (crest_factor_db / 20.0) if rms_dbfs > -149.0 else 0.0

    loudness = _compute_lufs_and_lra(audio, int(sample_rate))
    bands, norm_basis = _compute_loudness_matched_spectrum(
        audio, int(sample_rate), loudness["integrated_lufs"], rms_dbfs
    )

    mono_power_env = np.mean(audio * audio, axis=1, dtype=np.float64)
    noise_floor_db, nf_valid, nf_reason, pause_frames = _compute_noise_floor(
        mono_power_env, int(sample_rate)
    )
    tail_to_body_db, ttb_valid, ttb_reason, ttb_events = _compute_tail_to_body(
        mono_power_env, int(sample_rate)
    )
    stereo = _compute_stereo_metrics(audio)

    return {
        "file_path": str(wav_path),
        "sample_rate": int(sample_rate),
        "channels": n_channels,
        "duration_sec": round(duration_sec, 4),
        "loudness": {
            "integrated_lufs": loudness["integrated_lufs"],
            "rms_dbfs": _round_opt(rms_dbfs, 3),
            "sample_peak_dbfs": _round_opt(sample_peak_dbfs, 3),
            "true_peak_dbtp": _round_opt(true_peak_dbtp, 3),
            "clipping_overs": clipping_overs,
        },
        "spectrum_db_loudness_matched": bands,
        "spectrum_norm_basis": norm_basis,
        "dynamics": {
            "crest_factor_db": _round_opt(crest_factor_db, 3),
            "peak_to_rms_ratio": _round_opt(peak_to_rms_ratio, 3),
            "short_term_lra_lu": loudness["short_term_lra_lu"],
            "noise_floor_dbfs": noise_floor_db,
        },
        "space": {
            "tail_to_body_db": tail_to_body_db,
            "mid_side_ratio_db": stereo["mid_side_ratio_db"],
            "side_to_mid_db": stereo["side_to_mid_db"],
            "stereo_width_ratio": stereo["stereo_width_ratio"],
            "phase_correlation": stereo["phase_correlation"],
            "mono_compatibility_warning": stereo["mono_compatibility_warning"],
        },
        "validity": {
            "lufs_valid": loudness["lufs_valid"],
            "lufs_reason": loudness["lufs_reason"],
            "lra_valid": loudness["lra_valid"],
            "lra_reason": loudness["lra_reason"],
            "noise_floor_valid": nf_valid,
            "noise_floor_reason": nf_reason,
            "pause_frames_found": pause_frames,
            "tail_to_body_valid": ttb_valid,
            "tail_to_body_reason": ttb_reason,
            "tail_events_found": ttb_events,
        },
    }


def _opt_diff(b: float | None, a: float | None, digits: int = 3) -> float | None:
    if b is None or a is None:
        return None
    return round(float(b) - float(a), digits)


def compute_ab_diff(
    metrics_a: dict[str, Any],
    metrics_b: dict[str, Any],
) -> dict[str, Any]:
    """Compute compact B - A delta metrics (including loudness-matched spectral diff)."""
    spec_a = metrics_a["spectrum_db_loudness_matched"]
    spec_b = metrics_b["spectrum_db_loudness_matched"]
    spectral_delta = {
        band: _opt_diff(spec_b.get(band), spec_a.get(band), 3)
        for band, _, _ in SPECTRAL_BANDS_HZ
    }

    return {
        "loudness_delta_lu": _opt_diff(
            metrics_b["loudness"]["integrated_lufs"],
            metrics_a["loudness"]["integrated_lufs"],
        ),
        "rms_delta_db": _opt_diff(
            metrics_b["loudness"]["rms_dbfs"],
            metrics_a["loudness"]["rms_dbfs"],
        ),
        "true_peak_delta_dbtp": _opt_diff(
            metrics_b["loudness"]["true_peak_dbtp"],
            metrics_a["loudness"]["true_peak_dbtp"],
        ),
        "clipping_overs_delta": (
            int(metrics_b["loudness"]["clipping_overs"])
            - int(metrics_a["loudness"]["clipping_overs"])
        ),
        "crest_factor_delta_db": _opt_diff(
            metrics_b["dynamics"]["crest_factor_db"],
            metrics_a["dynamics"]["crest_factor_db"],
        ),
        "lra_delta_lu": _opt_diff(
            metrics_b["dynamics"]["short_term_lra_lu"],
            metrics_a["dynamics"]["short_term_lra_lu"],
        ),
        "noise_floor_delta_db": _opt_diff(
            metrics_b["dynamics"]["noise_floor_dbfs"],
            metrics_a["dynamics"]["noise_floor_dbfs"],
        ),
        "tail_to_body_delta_db": _opt_diff(
            metrics_b["space"]["tail_to_body_db"],
            metrics_a["space"]["tail_to_body_db"],
        ),
        "side_to_mid_delta_db": _opt_diff(
            metrics_b["space"]["side_to_mid_db"],
            metrics_a["space"]["side_to_mid_db"],
        ),
        "phase_correlation_delta": _opt_diff(
            metrics_b["space"]["phase_correlation"],
            metrics_a["space"]["phase_correlation"],
            4,
        ),
        "spectral_delta_db_loudness_matched": spectral_delta,
    }


def analyze_ab_wavs(
    path_a: Path | str,
    path_b: Path | str,
    *,
    a_label: str = "before",
    b_label: str = "after",
) -> dict[str, Any]:
    """Analyze two WAV files and return both metric dicts plus their B - A diff."""
    metrics_a = analyze_wav(path_a)
    metrics_b = analyze_wav(path_b)
    return {
        "mode": "ab_diff",
        "a_label": a_label,
        "b_label": b_label,
        "a_metrics": metrics_a,
        "b_metrics": metrics_b,
        "diff": compute_ab_diff(metrics_a, metrics_b),
    }
