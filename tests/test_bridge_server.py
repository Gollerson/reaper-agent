"""Unit tests for bridge.service and real MCP stdio integration test."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable

from bridge.ipc_client import ReaperIpcClient
from bridge.midi_parser import write_simple_midi_file
from bridge.service import ReaperBridgeService

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    HAS_MCP = True
except ImportError:
    HAS_MCP = False

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeWorker:
    def __init__(
        self,
        root: Path,
        handler: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> None:
        self.root = root
        self.ipc_dir = root / "ipc"
        self.inbox_dir = self.ipc_dir / "inbox"
        self.outbox_dir = self.ipc_dir / "outbox"
        self.heartbeat_path = self.ipc_dir / "heartbeat.json"
        self.handler = handler
        self.seen_jobs: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        self._write_heartbeat()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _write_heartbeat(self) -> None:
        hb = {
            "status": "running",
            "timestamp": time.time(),
            "reaper_version": "7.30",
            "active_project_path": "C:/Songs/Demo.rpp",
            "is_dirty": False,
        }
        tmp = self.heartbeat_path.with_name("heartbeat.json.tmp")
        tmp.write_text(json.dumps(hb), encoding="utf-8")
        try:
            os.replace(tmp, self.heartbeat_path)
        except PermissionError:
            tmp.unlink(missing_ok=True)

    def _run(self) -> None:
        last_hb = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_hb >= 1.0:
                self._write_heartbeat()
                last_hb = now
            for job_path in sorted(self.inbox_dir.glob("*.json")):
                job = json.loads(job_path.read_text(encoding="utf-8"))
                self.seen_jobs.append(job)
                job_path.unlink(missing_ok=True)
                resp = self.handler(job)
                out_tmp = self.outbox_dir / f"{job['job_id']}.json.tmp"
                out_final = self.outbox_dir / f"{job['job_id']}.json"
                out_tmp.write_text(
                    json.dumps(resp, ensure_ascii=False), encoding="utf-8"
                )
                os.replace(out_tmp, out_final)
            time.sleep(0.01)


class TestReaperBridgeService(unittest.TestCase):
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

    def test_worker_not_running_returns_structured_error(self) -> None:
        res = self.service.get_state_snapshot()
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "WORKER_NOT_RUNNING")

    def test_get_state_snapshot_passes_filters(self) -> None:
        worker = _FakeWorker(
            self.root,
            lambda job: {
                "ok": True,
                "job_id": job["job_id"],
                "action": job["action"],
                "result": {"state_hash": "0123456789abcdef", "tracks": []},
            },
        )
        worker.start()
        try:
            res = self.service.get_state_snapshot(
                track_guids=["{TR-1}"],
                fx_guids=["{FX-1}"],
                param_query="freq|gain",
                include_items=False,
            )
        finally:
            worker.stop()

        self.assertTrue(res["ok"])
        self.assertEqual(len(worker.seen_jobs), 1)
        params = worker.seen_jobs[0]["params"]
        self.assertEqual(params["track_guids"], ["{TR-1}"])
        self.assertEqual(params["fx_guids"], ["{FX-1}"])
        self.assertEqual(params["param_query"], "freq|gain")
        self.assertFalse(params["include_items"])

    def test_apply_param_patch_validates_non_empty(self) -> None:
        res = self.service.apply_param_patch([])
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INVALID_PARAMS")

    def test_apply_param_patch_forwards_fx_add(self) -> None:
        worker = _FakeWorker(
            self.root,
            lambda job: {
                "ok": True,
                "job_id": job["job_id"],
                "action": job["action"],
                "result": {
                    "applied_count": len(job["params"]["patches"]),
                    "results": [
                        {
                            "index": 0,
                            "type": "fx_add",
                            "fx_guid": "{FX-NEW}",
                            "fx_name": "VST: ReaEQ (Cockos)",
                        }
                    ],
                },
            },
        )
        worker.start()
        try:
            res = self.service.apply_param_patch(
                [
                    {
                        "type": "fx_add",
                        "track_guid": "{TR-1}",
                        "fx_name": "ReaEQ",
                        "skip_if_exists": True,
                    }
                ],
                turn_id="fx-add-test",
            )
        finally:
            worker.stop()

        self.assertTrue(res["ok"])
        self.assertEqual(worker.seen_jobs[0]["params"]["patches"][0]["type"], "fx_add")
        self.assertEqual(res["result"]["results"][0]["fx_guid"], "{FX-NEW}")

    def test_apply_param_patch_forwards_envelope_points(self) -> None:
        worker = _FakeWorker(
            self.root,
            lambda job: {
                "ok": True,
                "job_id": job["job_id"],
                "action": job["action"],
                "result": {
                    "applied_count": 1,
                    "results": [
                        {
                            "index": 0,
                            "type": "envelope_points",
                            "target": "track_volume",
                            "points_written": 3,
                        }
                    ],
                },
            },
        )
        worker.start()
        try:
            res = self.service.apply_param_patch(
                [
                    {
                        "type": "envelope_points",
                        "track_guid": "{TR-1}",
                        "target": "track_volume",
                        "points": [
                            {"time_sec": 0.0, "value_db": -12.0},
                            {"time_sec": 4.0, "value_db": -6.0},
                            {"time_sec": 8.0, "value_db": -9.0},
                        ],
                    }
                ],
                turn_id="env-test",
            )
        finally:
            worker.stop()

        self.assertTrue(res["ok"])
        sent = worker.seen_jobs[0]["params"]["patches"][0]
        self.assertEqual(sent["type"], "envelope_points")
        self.assertEqual(len(sent["points"]), 3)

    def test_apply_stage_midi_parses_mid_file_and_routes(self) -> None:
        mid_path = self.root / "piano.mid"
        write_simple_midi_file(
            mid_path,
            notes=[{"start_sec": 0.0, "end_sec": 0.5, "pitch": 60, "velocity": 96}],
            ccs=[{"time_sec": 0.0, "cc": 64, "value": 127}],
            bpm=120.0,
        )
        worker = _FakeWorker(
            self.root,
            lambda job: {
                "ok": True,
                "job_id": job["job_id"],
                "action": job["action"],
                "result": {
                    "stage_track_name": "[STAGE] Piano",
                    "note_count": len(job["params"]["notes"]),
                    "cc_count": len(job["params"]["ccs"]),
                },
            },
        )
        worker.start()
        try:
            res = self.service.apply_stage_midi(
                "Piano",
                start_sec=4.0,
                midi_path=str(mid_path),
                route_to_track_guid="{KONTAKT-GUID}",
            )
        finally:
            worker.stop()

        self.assertTrue(res["ok"])
        self.assertEqual(res["result"]["note_count"], 1)
        self.assertEqual(res["result"]["cc_count"], 1)
        sent = worker.seen_jobs[0]["params"]
        self.assertEqual(sent["start_sec"], 4.0)
        self.assertEqual(sent["route_to_track_guid"], "{KONTAKT-GUID}")
        self.assertEqual(sent["notes"][0]["pitch"], 60)
        self.assertEqual(sent["ccs"][0]["cc"], 64)

    def test_apply_stage_midi_missing_file_returns_error(self) -> None:
        res = self.service.apply_stage_midi(
            "Piano", midi_path=str(self.root / "missing.mid")
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "MIDI_FILE_NOT_FOUND")

    def test_apply_stage_midi_requires_source(self) -> None:
        res = self.service.apply_stage_midi("Piano")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "INVALID_PARAMS")

    def _make_sine_wav(self, path: Path, amp: float = 0.25, duration_sec: float = 1.0) -> Path:
        import math
        import numpy as np
        import soundfile as sf

        sr = 48_000
        t = np.arange(int(sr * duration_sec), dtype=np.float64) / sr
        sig = amp * np.sin(2.0 * math.pi * 1000.0 * t)
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(path), np.column_stack([sig, sig]), sr, subtype="FLOAT")
        return path

    def test_analyze_audio_offline_single_and_ab(self) -> None:
        wav_a = self._make_sine_wav(self.root / "a.wav", amp=0.2)
        wav_b = self._make_sine_wav(self.root / "b.wav", amp=0.4)

        single = self.service.analyze_audio(wav_path=str(wav_a))
        self.assertTrue(single["ok"])
        self.assertEqual(single["mode"], "single")
        self.assertIn("loudness", single["metrics"])

        ab = self.service.analyze_audio(
            wav_path=str(wav_b), reference_wav_path=str(wav_a)
        )
        self.assertTrue(ab["ok"])
        self.assertEqual(ab["mode"], "ab_diff")
        self.assertAlmostEqual(ab["diff"]["rms_delta_db"], 6.02, delta=0.1)

    def test_analyze_audio_live_track_ab_via_worker(self) -> None:
        renders_dir = self.root / "renders"
        pre_wav = self._make_sine_wav(renders_dir / "ab1_pre.wav", amp=0.2)
        post_wav = self._make_sine_wav(renders_dir / "ab1_post.wav", amp=0.4)

        worker = _FakeWorker(
            self.root,
            lambda job: {
                "ok": True,
                "job_id": job["job_id"],
                "action": job["action"],
                "result": {
                    "render_mode": "track_ab",
                    "track_guid": "{TR-1}",
                    "pre_render_id": "ab1_pre",
                    "post_render_id": "ab1_post",
                    "pre_wav_path": str(pre_wav),
                    "post_wav_path": str(post_wav),
                    "start_sec": 0.0,
                    "end_sec": 1.0,
                    "duration_sec": 1.0,
                },
            },
        )
        worker.start()
        try:
            res = self.service.analyze_audio(
                render_mode="track_ab",
                track_guid="{TR-1}",
                start_sec=0.0,
                end_sec=1.0,
                keep_wav=False,
            )
        finally:
            worker.stop()

        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "ab_diff")
        self.assertEqual(res["a_label"], "pre_fx")
        self.assertEqual(res["b_label"], "post_fx")
        self.assertAlmostEqual(res["diff"]["rms_delta_db"], 6.02, delta=0.1)
        # keep_wav=False must clean up rendered temp files
        self.assertFalse(pre_wav.exists())
        self.assertFalse(post_wav.exists())

    def test_analyze_audio_bake_loop_compare_to_render_id(self) -> None:
        renders_dir = self.root / "renders"
        ref_wav = self._make_sine_wav(renders_dir / "pass1_master.wav", amp=0.2)
        new_wav = self._make_sine_wav(renders_dir / "pass2_master.wav", amp=0.4)
        self.assertTrue(ref_wav.is_file())

        worker = _FakeWorker(
            self.root,
            lambda job: {
                "ok": True,
                "job_id": job["job_id"],
                "action": job["action"],
                "result": {
                    "render_mode": "master",
                    "render_id": "pass2_master",
                    "wav_path": str(new_wav),
                    "start_sec": 0.0,
                    "end_sec": 1.0,
                    "duration_sec": 1.0,
                },
            },
        )
        worker.start()
        try:
            res = self.service.analyze_audio(
                render_mode="master",
                compare_to_render_id="pass1_master",
            )
        finally:
            worker.stop()

        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "ab_diff")
        self.assertEqual(res["reference_render_id"], "pass1_master")
        self.assertEqual(res["render_id"], "pass2_master")
        self.assertAlmostEqual(res["diff"]["rms_delta_db"], 6.02, delta=0.1)

    def test_analyze_audio_errors(self) -> None:
        r1 = self.service.analyze_audio(wav_path=str(self.root / "nope.wav"))
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["error_code"], "AUDIO_FILE_NOT_FOUND")

        r2 = self.service.analyze_audio(compare_to_render_id="does_not_exist")
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error_code"], "RENDER_ID_NOT_FOUND")

        r3 = self.service.analyze_audio(render_mode="track_ab")
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["error_code"], "INVALID_PARAMS")


@unittest.skipUnless(HAS_MCP, "mcp package not installed in active interpreter")
class TestMcpStdioIntegration(unittest.TestCase):
    def test_stdio_server_initialize_list_and_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            worker = _FakeWorker(
                root,
                lambda job: {
                    "ok": True,
                    "job_id": job["job_id"],
                    "action": job["action"],
                    "result": {
                        "state_hash": "deadbeef01234567",
                        "project": {"bpm": 120.0, "track_count": 0},
                        "ui_context": {},
                        "tracks": [],
                    },
                },
            )
            worker.start()
            try:
                async def run_client() -> tuple[set[str], dict[str, Any]]:
                    env = os.environ.copy()
                    env["REAPER_AGENT_ROOT"] = str(root)
                    params = StdioServerParameters(
                        command=sys.executable,
                        args=["-m", "bridge.server"],
                        env=env,
                        cwd=str(REPO_ROOT),
                    )
                    async with stdio_client(params) as (read_stream, write_stream):
                        async with ClientSession(read_stream, write_stream) as session:
                            await session.initialize()
                            tools_resp = await session.list_tools()
                            tool_names = {t.name for t in tools_resp.tools}
                            call_resp = await session.call_tool(
                                "get_state_snapshot",
                                {"include_items": False},
                            )
                            text_payload = call_resp.content[0].text
                            return tool_names, json.loads(text_payload)

                tool_names, payload = asyncio.run(run_client())
            finally:
                worker.stop()

            self.assertEqual(
                tool_names,
                {
                    "get_state_snapshot",
                    "get_track_midi",
                    "apply_param_patch",
                    "apply_stage_midi",
                    "analyze_audio",
                    "transcribe_stem",
                },
            )
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["result"]["state_hash"], "deadbeef01234567")

    def test_stdio_server_calls_transcribe_stem_test_onset(self) -> None:
        import math
        import numpy as np
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sr = 48_000
            buf = np.zeros(sr, dtype=np.float64)
            t = np.arange(int(0.35 * sr), dtype=np.float64) / sr
            buf[int(0.1 * sr) : int(0.45 * sr)] = 0.5 * np.sin(2.0 * math.pi * 440.0 * t)
            wav_path = root / "a4.wav"
            out_mid = root / "a4.mid"
            sf.write(str(wav_path), buf, sr, subtype="FLOAT")

            async def run_client() -> dict[str, Any]:
                env = os.environ.copy()
                env["REAPER_AGENT_ROOT"] = str(root)
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "bridge.server"],
                    env=env,
                    cwd=str(REPO_ROOT),
                )
                async with stdio_client(params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        call_resp = await session.call_tool(
                            "transcribe_stem",
                            {
                                "audio_path": str(wav_path),
                                "instrument_type": "monophonic_lead",
                                "backend": "test_onset",
                                "use_reaper_tempo_map": False,
                                "output_mid_path": str(out_mid),
                            },
                        )
                        return json.loads(call_resp.content[0].text)

            payload = asyncio.run(run_client())
            self.assertTrue(payload["ok"], f"Unexpected failure: {payload}")
            self.assertEqual(payload["notes"][0]["pitch"], 69)  # A4 = 440 Hz
            self.assertTrue(out_mid.is_file())

    def test_stdio_server_calls_analyze_audio_offline(self) -> None:
        import math
        import numpy as np
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sr = 48_000
            t = np.arange(sr, dtype=np.float64) / sr
            wav_path = root / "probe.wav"
            sf.write(str(wav_path), 0.3 * np.sin(2.0 * math.pi * 1000.0 * t), sr, subtype="FLOAT")

            async def run_client() -> dict[str, Any]:
                env = os.environ.copy()
                env["REAPER_AGENT_ROOT"] = str(root)
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", "bridge.server"],
                    env=env,
                    cwd=str(REPO_ROOT),
                )
                async with stdio_client(params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        call_resp = await session.call_tool(
                            "analyze_audio",
                            {"wav_path": str(wav_path)},
                        )
                        return json.loads(call_resp.content[0].text)

            payload = asyncio.run(run_client())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["mode"], "single")
            self.assertTrue(payload["metrics"]["validity"]["lufs_valid"])


if __name__ == "__main__":
    unittest.main()
