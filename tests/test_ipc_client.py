"""Offline unit tests for bridge.ipc_client.ReaperIpcClient."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bridge.ipc_client import (
    JobTimeoutError,
    ReaperExecutionError,
    ReaperIpcClient,
    WorkerNotRunningError,
)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class TestReaperIpcClient(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.client = ReaperIpcClient(
            self.root,
            default_timeout_sec=1.0,
            heartbeat_max_age_sec=5.0,
            poll_interval_sec=0.01,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_fresh_heartbeat(self, **overrides: object) -> None:
        payload: dict[str, object] = {
            "status": "running",
            "timestamp": time.time(),
            "reaper_version": "7.30",
            "active_project_path": "C:/Songs/Demo.rpp",
            "is_dirty": False,
        }
        payload.update(overrides)
        _write_json(self.client.heartbeat_path, payload)

    def test_heartbeat_missing_raises(self) -> None:
        with self.assertRaises(WorkerNotRunningError):
            self.client.check_heartbeat()

    def test_heartbeat_stopped_raises(self) -> None:
        self._write_fresh_heartbeat(status="stopped")
        with self.assertRaises(WorkerNotRunningError):
            self.client.check_heartbeat()

    def test_heartbeat_stale_raises(self) -> None:
        self._write_fresh_heartbeat(timestamp=time.time() - 30.0)
        with self.assertRaises(WorkerNotRunningError):
            self.client.check_heartbeat()

    def test_heartbeat_fresh_returns_payload(self) -> None:
        self._write_fresh_heartbeat()
        hb = self.client.check_heartbeat()
        self.assertEqual(hb["status"], "running")
        self.assertEqual(hb["reaper_version"], "7.30")

    def test_send_job_atomic_utf8_roundtrip_and_cleanup(self) -> None:
        self._write_fresh_heartbeat()
        seen_job: dict[str, object] = {}
        stop_event = threading.Event()
        utf8_name = "ÄÖÜ Test-Spur ß"

        def fake_worker() -> None:
            while not stop_event.is_set():
                jobs = list(self.client.inbox_dir.glob("*.json"))
                if jobs:
                    job_path = jobs[0]
                    # Verify no leftover .tmp file in inbox
                    self.assertEqual(list(self.client.inbox_dir.glob("*.tmp")), [])
                    job = json.loads(job_path.read_text(encoding="utf-8"))
                    seen_job.update(job)
                    job_path.unlink()
                    resp = {
                        "ok": True,
                        "job_id": job["job_id"],
                        "action": job["action"],
                        "result": {"name": job["params"]["name"]},
                    }
                    out_tmp = self.client.outbox_dir / f"{job['job_id']}.json.tmp"
                    out_final = self.client.outbox_dir / f"{job['job_id']}.json"
                    out_tmp.write_text(
                        json.dumps(resp, ensure_ascii=False), encoding="utf-8"
                    )
                    out_tmp.replace(out_final)
                    return
                time.sleep(0.01)

        worker = threading.Thread(target=fake_worker, daemon=True)
        worker.start()
        try:
            response = self.client.send_job(
                "test_create_track",
                {"name": utf8_name},
                turn_id="turn-42",
                description="Create UTF-8 track",
                expected_project_path="C:/Songs/Demo.rpp",
            )
        finally:
            stop_event.set()
            worker.join(timeout=1.0)

        self.assertTrue(response["ok"])
        self.assertEqual(response["result"]["name"], utf8_name)
        self.assertEqual(seen_job["turn_id"], "turn-42")
        self.assertEqual(seen_job["description"], "Create UTF-8 track")
        self.assertEqual(seen_job["expected_project_path"], "C:/Songs/Demo.rpp")
        self.assertIn("created_at", seen_job)
        self.assertEqual(seen_job["ttl_sec"], 60)
        # Outbox file must be removed after consumption
        self.assertEqual(list(self.client.outbox_dir.glob("*.json")), [])

    def test_send_job_timeout_raises_and_cleans_inbox(self) -> None:
        self._write_fresh_heartbeat()
        with self.assertRaises(JobTimeoutError):
            self.client.send_job("ping", timeout_sec=0.15)
        self.assertEqual(list(self.client.inbox_dir.glob("*.json")), [])

    def test_send_job_raise_on_error(self) -> None:
        self._write_fresh_heartbeat()

        def fake_error_worker() -> None:
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                jobs = list(self.client.inbox_dir.glob("*.json"))
                if jobs:
                    job = json.loads(jobs[0].read_text(encoding="utf-8"))
                    jobs[0].unlink()
                    _write_json(
                        self.client.outbox_dir / f"{job['job_id']}.json",
                        {
                            "ok": False,
                            "job_id": job["job_id"],
                            "error_code": "EXECUTION_ERROR",
                            "error": "boom",
                            "rolled_back": True,
                        },
                    )
                    return
                time.sleep(0.01)

        worker = threading.Thread(target=fake_error_worker, daemon=True)
        worker.start()
        try:
            with self.assertRaises(ReaperExecutionError) as ctx:
                self.client.send_job("test_failing_mutation", raise_on_error=True)
            self.assertEqual(ctx.exception.error_code, "EXECUTION_ERROR")
            self.assertTrue(ctx.exception.rolled_back)
        finally:
            worker.join(timeout=1.0)


if __name__ == "__main__":
    unittest.main()
