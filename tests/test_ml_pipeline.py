"""Unit & subprocess integration tests for the Phase 4a ML pipeline."""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from bridge.ipc_client import ReaperIpcClient
from bridge.midi_parser import parse_midi_file
from bridge.service import ReaperBridgeService
from ml.device_utils import select_profile_from_specs
from ml.drum_maps import apply_drum_map, map_drum_pitch
from ml.postprocess import (
    TempoGrid,
    apply_groove_lock,
    cleanup_notes,
    thin_ccs,
)

SR = 48_000


def _make_melodic_wav(path: Path) -> Path:
    """Create a 3-note WAV: C4 (60), E4 (64), G4 (67) separated by silence."""
    buf = np.zeros(int(SR * 2.0), dtype=np.float64)
    specs = [
        (0.10, 0.45, 261.6256),  # C4 = 60
        (0.65, 1.00, 329.6276),  # E4 = 64
        (1.20, 1.55, 391.9954),  # G4 = 67
    ]
    for s_sec, e_sec, freq in specs:
        i0, i1 = int(s_sec * SR), int(e_sec * SR)
        t = np.arange(i1 - i0, dtype=np.float64) / SR
        env = np.minimum(1.0, np.minimum(t / 0.01, (e_sec - s_sec - t) / 0.01))
        buf[i0:i1] += 0.5 * env * np.sin(2.0 * math.pi * freq * t)
    sf.write(str(path), buf, SR, subtype="FLOAT")
    return path


class TestDeviceProfileSelection(unittest.TestCase):
    def test_gtx_1060_3gb_pascal(self) -> None:
        prof = select_profile_from_specs(
            cuda_available=True,
            gpu_name="NVIDIA GeForce GTX 1060 3GB",
            total_vram_gb=3.0,
            compute_capability=(6, 1),
            bf16_supported=False,
        )
        self.assertEqual(prof["device"], "cuda")
        self.assertEqual(prof["sm_arch"], "sm_61")
        self.assertEqual(prof["precision"], "fp32")
        self.assertEqual(prof["batch_size"], 1)
        self.assertEqual(prof["recommended_model"], "ymt3_plus")
        self.assertEqual(prof["max_chunk_sec"], 30.0)
        self.assertTrue(any("cu124" in w for w in prof["warnings"]))

    def test_gtx_1060_6gb_pascal(self) -> None:
        prof = select_profile_from_specs(
            cuda_available=True,
            gpu_name="NVIDIA GeForce GTX 1060 6GB",
            total_vram_gb=6.0,
            compute_capability=(6, 1),
            bf16_supported=False,
            requested_precision="bf16",  # Must safely downgrade to fp32
        )
        self.assertEqual(prof["precision"], "fp32")
        self.assertEqual(prof["batch_size"], 2)
        self.assertEqual(prof["recommended_model"], "yptf_moe")
        self.assertEqual(prof["max_chunk_sec"], 60.0)
        self.assertTrue(any("downgraded" in w for w in prof["warnings"]))

    def test_rtx_4070_super_12gb_ada(self) -> None:
        prof = select_profile_from_specs(
            cuda_available=True,
            gpu_name="NVIDIA GeForce RTX 4070 SUPER",
            total_vram_gb=12.0,
            compute_capability=(8, 9),
            bf16_supported=True,
        )
        self.assertEqual(prof["precision"], "bf16")
        self.assertEqual(prof["batch_size"], 8)
        self.assertEqual(prof["recommended_model"], "yptf_moe")
        self.assertEqual(prof["max_chunk_sec"], 120.0)

    def test_cpu_fallback(self) -> None:
        prof = select_profile_from_specs(
            cuda_available=False,
            requested_device="cuda",
            requested_precision="bf16",
        )
        self.assertEqual(prof["device"], "cpu")
        self.assertEqual(prof["precision"], "fp32")
        self.assertEqual(prof["batch_size"], 1)
        self.assertEqual(prof["recommended_model"], "ymt3_plus")


class TestDrumMaps(unittest.TestCase):
    def test_gm_to_ad2_critical_mappings(self) -> None:
        self.assertEqual(map_drum_pitch(35, "ad2"), 36)  # Kick
        self.assertEqual(map_drum_pitch(36, "ad2"), 36)  # Kick
        self.assertEqual(map_drum_pitch(38, "ad2"), 38)  # Snare Open
        self.assertEqual(map_drum_pitch(40, "ad2"), 37)  # Rimshot
        self.assertEqual(map_drum_pitch(37, "ad2"), 42)  # Sidestick (CRITICAL)
        self.assertEqual(map_drum_pitch(42, "ad2"), 49)  # Closed HH
        self.assertEqual(map_drum_pitch(44, "ad2"), 48)  # Pedal HH
        self.assertEqual(map_drum_pitch(46, "ad2"), 55)  # Open HH
        self.assertEqual(map_drum_pitch(41, "ad2"), 65)  # Tom 4
        self.assertEqual(map_drum_pitch(43, "ad2"), 67)  # Tom 3
        self.assertEqual(map_drum_pitch(45, "ad2"), 69)  # Tom 2
        self.assertEqual(map_drum_pitch(48, "ad2"), 71)  # Tom 1
        self.assertEqual(map_drum_pitch(49, "ad2"), 77)  # Crash 1
        self.assertEqual(map_drum_pitch(57, "ad2"), 79)  # Crash 2
        self.assertEqual(map_drum_pitch(51, "ad2"), 60)  # Ride Tip
        self.assertEqual(map_drum_pitch(53, "ad2"), 61)  # Ride Bell
        # GM passthrough
        self.assertEqual(map_drum_pitch(42, "gm"), 42)

    def test_apply_drum_map_histogram_and_channel(self) -> None:
        notes = [
            {"start_sec": 0.0, "end_sec": 0.1, "pitch": 36, "velocity": 100, "channel": 9},
            {"start_sec": 0.2, "end_sec": 0.3, "pitch": 37, "velocity": 80, "channel": 9},
            {"start_sec": 0.4, "end_sec": 0.5, "pitch": 42, "velocity": 70, "channel": 9},
        ]
        mapped, stats = apply_drum_map(notes, target_map="ad2")
        self.assertEqual([n["pitch"] for n in mapped], [36, 42, 49])
        self.assertTrue(all(n["channel"] == 0 for n in mapped))
        self.assertEqual(stats["remapped_notes"], 2)
        self.assertEqual(stats["histogram"]["kick"], 1)
        self.assertEqual(stats["histogram"]["snare"], 1)
        self.assertEqual(stats["histogram"]["hihat"], 1)


class TestPostprocess(unittest.TestCase):
    def test_cleanup_notes_filters_ghosts_and_trims_overlaps(self) -> None:
        notes = [
            {"start_sec": 0.0, "end_sec": 0.5, "pitch": 60, "velocity": 90, "channel": 0},
            {"start_sec": 0.3, "end_sec": 0.7, "pitch": 60, "velocity": 95, "channel": 0},
            {"start_sec": 0.8, "end_sec": 0.81, "pitch": 64, "velocity": 90, "channel": 0},  # too short
            {"start_sec": 1.0, "end_sec": 1.4, "pitch": 67, "velocity": 5, "channel": 0},    # too quiet
        ]
        cleaned, stats = cleanup_notes(notes, min_duration_sec=0.03, min_velocity=12, min_gap_sec=0.005)
        self.assertEqual(len(cleaned), 2)
        self.assertEqual(stats["dropped_short"], 1)
        self.assertEqual(stats["dropped_quiet"], 1)
        self.assertEqual(stats["overlaps_trimmed"], 1)
        self.assertLessEqual(cleaned[0]["end_sec"], 0.295)

    def test_thin_ccs_preserves_pedal_edges(self) -> None:
        ccs = [
            {"time_sec": 0.0, "cc": 64, "value": 0, "channel": 0},
            {"time_sec": 0.005, "cc": 64, "value": 1, "channel": 0},
            {"time_sec": 0.010, "cc": 64, "value": 127, "channel": 0},  # must keep!
            {"time_sec": 0.015, "cc": 64, "value": 126, "channel": 0},
            {"time_sec": 0.020, "cc": 64, "value": 127, "channel": 0},  # must keep!
            {"time_sec": 0.500, "cc": 64, "value": 0, "channel": 0},    # must keep!
        ]
        out, stats = thin_ccs(ccs, min_interval_sec=0.02, min_delta=5)
        self.assertGreater(stats["dropped_ccs"], 0)
        vals = [c["value"] for c in out]
        self.assertEqual(vals[0], 0)
        self.assertIn(127, vals)
        self.assertEqual(vals[-1], 0)

    def test_tempo_grid_and_clamped_groove_lock(self) -> None:
        # At 120 BPM (0.5 s/beat), then 60 BPM (1.0 s/beat) from t=1.0 s (beat 2)
        grid = TempoGrid(
            bpm=120.0,
            tempo_markers=[{"time_sec": 1.0, "bpm": 60.0}],
        )
        self.assertAlmostEqual(grid.sec_to_beat(0.5), 1.0, places=4)
        self.assertAlmostEqual(grid.sec_to_beat(1.0), 2.0, places=4)
        self.assertAlmostEqual(grid.sec_to_beat(2.0), 3.0, places=4)
        self.assertAlmostEqual(grid.beat_to_sec(3.0), 2.0, places=4)

        # Note at 0.560 s is 60 ms late from beat 1 (0.500 s).
        # With groove_strength=0.5 -> desired shift = -30 ms, clamped to -25 ms -> 0.535 s!
        notes = [{"start_sec": 0.560, "end_sec": 0.860, "pitch": 60, "velocity": 90, "channel": 0}]
        locked, stats = apply_groove_lock(
            notes,
            groove_strength=0.5,
            max_shift_ms=25.0,
            tempo_grid=grid,
            grid_subdivision=1.0,
        )
        self.assertEqual(stats["clamped_count"], 1)
        self.assertAlmostEqual(locked[0]["start_sec"], 0.535, delta=0.001)
        self.assertAlmostEqual(locked[0]["end_sec"], 0.835, delta=0.001)


class TestTranscribeStemIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.client = ReaperIpcClient(
            self.root,
            default_timeout_sec=2.0,
            heartbeat_max_age_sec=5.0,
            poll_interval_sec=0.01,
        )
        self.service = ReaperBridgeService(self.client)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_test_onset_backend_transcribes_melodic_wav_with_progress(self) -> None:
        wav = _make_melodic_wav(self.root / "melody.wav")
        out_mid = self.root / "melody.mid"
        progress_events: list[tuple[float, str]] = []

        res = self.service.transcribe_stem(
            audio_path=str(wav),
            instrument_type="piano",
            backend="test_onset",
            groove_strength=0.5,
            max_shift_ms=25.0,
            use_reaper_tempo_map=False,
            bpm=120.0,
            output_mid_path=str(out_mid),
            on_progress=lambda p, m: progress_events.append((p, m)),
        )
        self.assertTrue(res.get("ok"), f"Unexpected failure: {res}")
        self.assertEqual(res["backend"], "test_onset")
        self.assertTrue(out_mid.is_file())
        self.assertGreater(len(progress_events), 0)
        self.assertEqual(len(res["notes"]), 3)
        self.assertEqual([n["pitch"] for n in res["notes"]], [60, 64, 67])
        self.assertEqual(res["recommended_stage_args"]["midi_path"], str(out_mid))
        parsed = parse_midi_file(out_mid)
        self.assertEqual(len(parsed["notes"]), 3)

    def test_yourmt3_default_returns_model_not_installed(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        weights_dir = repo_root / "ml" / "weights" / "yourmt3"
        if (
            (repo_root / "ml" / "vendor" / "YourMT3" / "amt" / "src" / "model").is_dir()
            and weights_dir.is_dir()
            and any(weights_dir.rglob("*.ckpt"))
        ):
            self.skipTest("YourMT3+ is installed locally in this workspace.")
        wav = _make_melodic_wav(self.root / "melody.wav")
        res = self.service.transcribe_stem(
            audio_path=str(wav),
            backend="yourmt3",
            use_reaper_tempo_map=False,
        )
        self.assertFalse(res.get("ok"))
        self.assertEqual(res.get("error_code"), "MODEL_NOT_INSTALLED")
        self.assertIn("setup_models.py", str(res.get("error", "")))

    def test_item_guid_resolution_reads_reaper_tempo_map(self) -> None:
        wav = _make_melodic_wav(self.root / "stem_item.wav")
        out_mid = self.root / "stem_item.mid"
        ipc_dir = self.root / "ipc"
        inbox = ipc_dir / "inbox"
        outbox = ipc_dir / "outbox"
        inbox.mkdir(parents=True, exist_ok=True)
        outbox.mkdir(parents=True, exist_ok=True)
        hb_path = ipc_dir / "heartbeat.json"
        hb_path.write_text(
            json.dumps(
                {
                    "status": "running",
                    "timestamp": time.time(),
                    "reaper_version": "7.30",
                    "active_project_path": "C:/Songs/Demo.rpp",
                }
            ),
            encoding="utf-8",
        )

        stop = threading.Event()

        def fake_worker() -> None:
            while not stop.is_set():
                for job_file in inbox.glob("*.json"):
                    job = json.loads(job_file.read_text(encoding="utf-8"))
                    job_file.unlink(missing_ok=True)
                    resp = {
                        "ok": True,
                        "job_id": job["job_id"],
                        "action": job["action"],
                        "result": {
                            "state_hash": "abc",
                            "project": {
                                "bpm": 128.0,
                                "timesig_num": 4,
                                "timesig_denom": 4,
                                "tempo_markers": [],
                            },
                            "ui_context": {
                                "selected_items": [
                                    {
                                        "item_guid": "{ITEM-42}",
                                        "track_guid": "{TR-1}",
                                        "start_sec": 8.0,
                                        "end_sec": 10.0,
                                        "length_sec": 2.0,
                                        "start_offset_sec": 0.0,
                                        "is_midi": False,
                                        "source_path": str(wav),
                                    }
                                ]
                            },
                            "tracks": [],
                        },
                    }
                    out_tmp = outbox / f"{job['job_id']}.json.tmp"
                    out_tmp.write_text(json.dumps(resp), encoding="utf-8")
                    os.replace(out_tmp, outbox / f"{job['job_id']}.json")
                time.sleep(0.01)

        t = threading.Thread(target=fake_worker, daemon=True)
        t.start()
        try:
            res = self.service.transcribe_stem(
                item_guid="{ITEM-42}",
                instrument_type="piano",
                backend="test_onset",
                output_mid_path=str(out_mid),
            )
        finally:
            stop.set()
            t.join(timeout=2.0)

        self.assertTrue(res.get("ok"), f"Unexpected failure: {res}")
        self.assertEqual(res["recommended_stage_args"]["start_sec"], 8.0)
        self.assertEqual([n["pitch"] for n in res["notes"]], [60, 64, 67])


if __name__ == "__main__":
    unittest.main()
