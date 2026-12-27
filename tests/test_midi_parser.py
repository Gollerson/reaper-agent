"""Unit tests for bridge.midi_parser (SMF Format 0 & 1)."""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from bridge.midi_parser import parse_midi_file, write_simple_midi_file


class TestMidiParser(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_format0_roundtrip_notes_ccs_pitch_bend(self) -> None:
        mid_path = self.tmp_dir / "fmt0.mid"
        write_simple_midi_file(
            mid_path,
            notes=[
                {"start_sec": 0.0, "end_sec": 0.5, "pitch": 60, "velocity": 100, "channel": 0},
                {"start_sec": 0.5, "end_sec": 1.0, "pitch": 64, "velocity": 80, "channel": 1},
            ],
            ccs=[
                {"time_sec": 0.0, "cc": 64, "value": 127, "channel": 0},
                {"time_sec": 0.25, "cc": 1, "value": 72, "channel": 0},
                {"time_sec": 0.75, "cc": 11, "value": 110, "channel": 1},
            ],
            pitch_bends=[
                {"time_sec": 0.5, "value": 10000, "channel": 1},
            ],
            bpm=120.0,
            format_type=0,
        )
        parsed = parse_midi_file(mid_path)
        self.assertAlmostEqual(parsed["duration_sec"], 1.0, places=3)
        self.assertEqual(len(parsed["notes"]), 2)
        self.assertEqual(parsed["notes"][0]["pitch"], 60)
        self.assertEqual(parsed["notes"][0]["velocity"], 100)
        self.assertAlmostEqual(parsed["notes"][0]["end_sec"], 0.5, places=3)
        self.assertEqual(parsed["notes"][1]["channel"], 1)
        self.assertAlmostEqual(parsed["notes"][1]["start_sec"], 0.5, places=3)

        self.assertEqual(len(parsed["ccs"]), 3)
        self.assertEqual(parsed["ccs"][0]["cc"], 64)
        self.assertEqual(parsed["ccs"][0]["value"], 127)
        self.assertAlmostEqual(parsed["ccs"][1]["time_sec"], 0.25, places=3)

        self.assertEqual(len(parsed["pitch_bends"]), 1)
        self.assertEqual(parsed["pitch_bends"][0]["value"], 10000)
        self.assertEqual(parsed["pitch_bends"][0]["channel"], 1)

    def test_format1_with_tempo_change(self) -> None:
        mid_path = self.tmp_dir / "fmt1_tempo.mid"
        # First beat (480 ticks) at 120 BPM = 0.5 s; second beat at 60 BPM = 1.0 s.
        write_simple_midi_file(
            mid_path,
            notes=[
                {"start_sec": 0.0, "end_sec": 0.5, "pitch": 60, "velocity": 90},
                {"start_sec": 0.5, "end_sec": 1.5, "pitch": 67, "velocity": 95},
            ],
            bpm=120.0,
            tpq=480,
            tempo_changes=[(480, 60.0)],
            format_type=1,
        )
        parsed = parse_midi_file(mid_path)
        self.assertEqual(len(parsed["notes"]), 2)
        self.assertAlmostEqual(parsed["notes"][0]["start_sec"], 0.0, places=3)
        self.assertAlmostEqual(parsed["notes"][0]["end_sec"], 0.5, places=3)
        self.assertAlmostEqual(parsed["notes"][1]["start_sec"], 0.5, places=3)
        self.assertAlmostEqual(parsed["notes"][1]["end_sec"], 1.5, places=3)
        self.assertAlmostEqual(parsed["duration_sec"], 1.5, places=3)

    def test_running_status_and_note_on_vel_zero(self) -> None:
        # Hand-craft Format 0 track at 120 BPM, 480 TPQ:
        # tick 0: Note-On ch0 pitch 60 vel 100
        # tick 240: running status pitch 64 vel 90
        # tick 480: running status pitch 60 vel 0 (Note-Off)
        # tick 480: running status pitch 64 vel 0 (Note-Off)
        trk_data = bytes(
            [
                0x00, 0x90, 60, 100,
                0x81, 0x70, 64, 90,   # delta = 240 (0x81 0x70)
                0x81, 0x70, 60, 0,    # delta = 240 -> tick 480
                0x00, 64, 0,          # delta = 0 -> tick 480
                0x00, 0xFF, 0x2F, 0x00,
            ]
        )
        smf = (
            b"MThd"
            + struct.pack(">IHHH", 6, 0, 1, 480)
            + b"MTrk"
            + struct.pack(">I", len(trk_data))
            + trk_data
        )
        mid_path = self.tmp_dir / "running.mid"
        mid_path.write_bytes(smf)

        parsed = parse_midi_file(mid_path)
        self.assertEqual(len(parsed["notes"]), 2)
        self.assertEqual(parsed["notes"][0]["pitch"], 60)
        self.assertAlmostEqual(parsed["notes"][0]["start_sec"], 0.0, places=3)
        self.assertAlmostEqual(parsed["notes"][0]["end_sec"], 0.5, places=3)
        self.assertEqual(parsed["notes"][1]["pitch"], 64)
        self.assertAlmostEqual(parsed["notes"][1]["start_sec"], 0.25, places=3)
        self.assertAlmostEqual(parsed["notes"][1]["end_sec"], 0.5, places=3)

    def test_invalid_file_raises(self) -> None:
        bad = self.tmp_dir / "bad.mid"
        bad.write_bytes(b"NOT_A_MIDI")
        with self.assertRaises(ValueError):
            parse_midi_file(bad)


if __name__ == "__main__":
    unittest.main()
