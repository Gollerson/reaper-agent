"""Synthetic-DSP unit tests for bridge.analyze_audio (Phase 3)."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from bridge.analyze_audio import analyze_ab_wavs, analyze_wav

SR = 48_000


def _write_wav(path: Path, data: np.ndarray, subtype: str = "FLOAT") -> Path:
    sf.write(str(path), data, SR, subtype=subtype)
    return path


class TestAnalyzeAudio(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pure_sine_levels_and_crest_factor(self) -> None:
        t = np.arange(SR * 2, dtype=np.float64) / SR
        amp = 0.5  # -6.02 dBFS peak, -9.03 dBFS RMS, crest = 3.01 dB
        sig = amp * np.sin(2.0 * math.pi * 1000.0 * t)
        wav = _write_wav(self.tmp_dir / "sine.wav", np.column_stack([sig, sig]))

        m = analyze_wav(wav)
        self.assertEqual(m["sample_rate"], SR)
        self.assertEqual(m["channels"], 2)
        self.assertAlmostEqual(m["loudness"]["sample_peak_dbfs"], -6.021, delta=0.05)
        self.assertAlmostEqual(m["loudness"]["rms_dbfs"], -9.031, delta=0.05)
        self.assertAlmostEqual(m["dynamics"]["crest_factor_db"], 3.010, delta=0.05)
        self.assertEqual(m["loudness"]["clipping_overs"], 0)
        self.assertTrue(m["validity"]["lufs_valid"])
        self.assertIsNotNone(m["loudness"]["integrated_lufs"])

    def test_true_peak_and_clipping_detection(self) -> None:
        t = np.arange(SR, dtype=np.float64) / SR
        sig = 1.2 * np.sin(2.0 * math.pi * 1000.0 * t)
        wav = _write_wav(self.tmp_dir / "clipped.wav", sig, subtype="FLOAT")

        m = analyze_wav(wav)
        self.assertGreater(m["loudness"]["true_peak_dbtp"], 1.0)
        self.assertGreater(m["loudness"]["clipping_overs"], 100)

    def test_loudness_matched_spectral_invariance_on_gain_change(self) -> None:
        t = np.arange(SR * 4, dtype=np.float64) / SR
        base = (
            0.05 * np.sin(2.0 * math.pi * 45.0 * t)
            + 0.12 * np.sin(2.0 * math.pi * 150.0 * t)
            + 0.18 * np.sin(2.0 * math.pi * 1000.0 * t)
            + 0.08 * np.sin(2.0 * math.pi * 3500.0 * t)
            + 0.06 * np.sin(2.0 * math.pi * 7000.0 * t)
            + 0.04 * np.sin(2.0 * math.pi * 12000.0 * t)
        )
        gain_6db = 10.0 ** (6.0 / 20.0)
        wav_a = _write_wav(self.tmp_dir / "base.wav", base)
        wav_b = _write_wav(self.tmp_dir / "louder.wav", base * gain_6db)

        res = analyze_ab_wavs(wav_a, wav_b, a_label="base", b_label="louder")
        diff = res["diff"]
        self.assertAlmostEqual(diff["rms_delta_db"], 6.0, delta=0.05)
        self.assertAlmostEqual(diff["loudness_delta_lu"], 6.0, delta=0.05)
        for band, delta in diff["spectral_delta_db_loudness_matched"].items():
            self.assertIsNotNone(delta, f"Expected non-null delta for {band}")
            self.assertAlmostEqual(
                delta, 0.0, delta=0.2, msg=f"Band {band} shifted after gain match"
            )

    def test_spectral_band_selectivity_sibilance(self) -> None:
        t = np.arange(SR * 3, dtype=np.float64) / SR
        base = 0.2 * np.sin(2.0 * math.pi * 500.0 * t)
        sibilant = base + 0.12 * np.sin(2.0 * math.pi * 7000.0 * t)
        wav_a = _write_wav(self.tmp_dir / "smooth.wav", base)
        wav_b = _write_wav(self.tmp_dir / "sibilant.wav", sibilant)

        res = analyze_ab_wavs(wav_a, wav_b)
        spec_d = res["diff"]["spectral_delta_db_loudness_matched"]
        self.assertGreater(spec_d["sibilance"], 15.0)
        self.assertLess(abs(spec_d["mid"]), 5.0)

    def test_lra_validity_short_vs_dynamic_clip(self) -> None:
        short_t = np.arange(int(SR * 1.5), dtype=np.float64) / SR
        short_wav = _write_wav(
            self.tmp_dir / "short.wav", 0.2 * np.sin(2.0 * math.pi * 440.0 * short_t)
        )
        m_short = analyze_wav(short_wav)
        self.assertFalse(m_short["validity"]["lra_valid"])
        self.assertIsNone(m_short["dynamics"]["short_term_lra_lu"])

        # 10 s clip with 5 s loud (-12 dBFS) and 5 s quiet (-28 dBFS) sections
        # so EBU Tech 3342 3.0 s short-term windows fully resolve both levels.
        dyn_t = np.arange(SR * 10, dtype=np.float64) / SR
        carrier = np.sin(2.0 * math.pi * 440.0 * dyn_t)
        env = np.where(dyn_t < 5.0, 10.0 ** (-12.0 / 20.0), 10.0 ** (-28.0 / 20.0))
        dyn_wav = _write_wav(self.tmp_dir / "dynamic.wav", carrier * env)
        m_dyn = analyze_wav(dyn_wav)
        self.assertTrue(m_dyn["validity"]["lra_valid"])
        self.assertGreater(m_dyn["dynamics"]["short_term_lra_lu"], 10.0)

    def test_noise_floor_validity_continuous_vs_paused(self) -> None:
        t = np.arange(SR * 3, dtype=np.float64) / SR
        cont_wav = _write_wav(
            self.tmp_dir / "cont.wav", 0.25 * np.sin(2.0 * math.pi * 440.0 * t)
        )
        m_cont = analyze_wav(cont_wav)
        self.assertFalse(m_cont["validity"]["noise_floor_valid"])
        self.assertIsNone(m_cont["dynamics"]["noise_floor_dbfs"])

        rng = np.random.default_rng(42)
        noise_amp = 10.0 ** (-50.0 / 20.0)
        sig = noise_amp * rng.standard_normal(SR * 4)
        # Active bursts in [0.2, 0.8], [1.4, 2.0], [2.6, 3.2]
        for s_sec, e_sec in ((0.2, 0.8), (1.4, 2.0), (2.6, 3.2)):
            idx0, idx1 = int(s_sec * SR), int(e_sec * SR)
            bt = np.arange(idx1 - idx0, dtype=np.float64) / SR
            sig[idx0:idx1] += 0.35 * np.sin(2.0 * math.pi * 440.0 * bt)
        paused_wav = _write_wav(self.tmp_dir / "paused.wav", sig)
        m_paused = analyze_wav(paused_wav)
        self.assertTrue(m_paused["validity"]["noise_floor_valid"])
        self.assertAlmostEqual(m_paused["dynamics"]["noise_floor_dbfs"], -50.0, delta=4.0)

    def test_tail_to_body_dry_vs_reverberant(self) -> None:
        n_total = SR * 3
        dry = np.zeros(n_total, dtype=np.float64)
        wet = np.zeros(n_total, dtype=np.float64)
        hit_times = (0.2, 0.9, 1.6, 2.3)

        hit_len = int(0.45 * SR)
        ht = np.arange(hit_len, dtype=np.float64) / SR
        tone = np.sin(2.0 * math.pi * 300.0 * ht)
        dry_env = np.exp(-ht / 0.018)
        wet_env = np.exp(-ht / 0.160)

        for start_sec in hit_times:
            i0 = int(start_sec * SR)
            dry[i0 : i0 + hit_len] += 0.8 * tone * dry_env
            wet[i0 : i0 + hit_len] += 0.8 * tone * wet_env

        wav_dry = _write_wav(self.tmp_dir / "dry.wav", dry)
        wav_wet = _write_wav(self.tmp_dir / "wet.wav", wet)
        res = analyze_ab_wavs(wav_dry, wav_wet, a_label="dry", b_label="wet")
        self.assertTrue(res["a_metrics"]["validity"]["tail_to_body_valid"])
        self.assertTrue(res["b_metrics"]["validity"]["tail_to_body_valid"])
        self.assertGreater(res["diff"]["tail_to_body_delta_db"], 5.0)

    def test_stereo_phase_correlation_and_mono(self) -> None:
        t = np.arange(SR, dtype=np.float64) / SR
        sig = 0.3 * np.sin(2.0 * math.pi * 440.0 * t)

        mono_wav = _write_wav(self.tmp_dir / "mono.wav", sig)
        m_mono = analyze_wav(mono_wav)
        self.assertEqual(m_mono["channels"], 1)
        self.assertEqual(m_mono["space"]["phase_correlation"], 1.0)
        self.assertIsNone(m_mono["space"]["side_to_mid_db"])
        self.assertFalse(m_mono["space"]["mono_compatibility_warning"])

        dual_mono_wav = _write_wav(
            self.tmp_dir / "dual_mono.wav", np.column_stack([sig, sig])
        )
        m_dm = analyze_wav(dual_mono_wav)
        self.assertAlmostEqual(m_dm["space"]["phase_correlation"], 1.0, places=3)
        self.assertFalse(m_dm["space"]["mono_compatibility_warning"])

        inverted_wav = _write_wav(
            self.tmp_dir / "inverted.wav", np.column_stack([sig, -sig])
        )
        m_inv = analyze_wav(inverted_wav)
        self.assertAlmostEqual(m_inv["space"]["phase_correlation"], -1.0, places=3)
        self.assertTrue(m_inv["space"]["mono_compatibility_warning"])


if __name__ == "__main__":
    unittest.main()
