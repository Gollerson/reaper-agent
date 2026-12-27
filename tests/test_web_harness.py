"""Unit & HTTP integration tests for app.web_harness and app.agent_runner."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any

from app.agent_runner import OpenCodeRunner, strip_ansi
from app.web_harness import create_server


class TestWebHarness(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_mode = os.environ.get("REAPER_AGENT_RUNNER_MODE")
        os.environ["REAPER_AGENT_RUNNER_MODE"] = "mock"
        self.server = create_server(self.root, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._srv_thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self._srv_thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._srv_thread.join(timeout=2.0)
        if self._old_mode is None:
            os.environ.pop("REAPER_AGENT_RUNNER_MODE", None)
        else:
            os.environ["REAPER_AGENT_RUNNER_MODE"] = self._old_mode
        self._tmp.cleanup()

    def _get_json(self, path: str) -> dict[str, Any]:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=3.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post_json(self, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_strip_ansi_cleans_terminal_codes(self) -> None:
        self.assertEqual(strip_ansi("\x1b[32mHallo\x1b[0m Welt"), "Hallo Welt")

    def test_build_agent_prompt_includes_recent_history(self) -> None:
        from app.agent_runner import build_agent_prompt

        prompt = build_agent_prompt(
            "Ja mach das",
            turn_id="dad-1",
            history=[
                {"role": "user", "text": "Mach den Bell-Sound interessanter"},
                {"role": "ai", "text": "Soll ich die Stereo-Breite aufdrehen?"},
            ],
        )
        self.assertIn("Ja mach das", prompt)
        self.assertIn("Stereo-Breite aufdrehen", prompt)

    def test_index_html_serves_german_ui(self) -> None:
        with urllib.request.urlopen(f"{self.base_url}/", timeout=3.0) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("REAPER KI-Assistent", html)
        self.assertIn("Übernehmen", html)
        self.assertIn("Rückgängig", html)

    def test_status_disconnected_without_heartbeat(self) -> None:
        st = self._get_json("/api/status")
        self.assertTrue(st["ok"])
        self.assertFalse(st["connected"])
        self.assertEqual(st["engine"]["engine"], "mock")

    def test_chat_mock_and_empty_prompt(self) -> None:
        empty = self._post_json("/api/chat", {"prompt": "   "})
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["error_code"], "EMPTY_PROMPT")

        ok_res = self._post_json("/api/chat", {"prompt": "Mach das Klavier wärmer"})
        self.assertTrue(ok_res["ok"])
        self.assertIn("wärmer", ok_res["reply"])

    def test_status_commit_and_rollback_with_fake_worker(self) -> None:
        ipc_dir = self.root / "ipc"
        inbox = ipc_dir / "inbox"
        outbox = ipc_dir / "outbox"
        inbox.mkdir(parents=True, exist_ok=True)
        outbox.mkdir(parents=True, exist_ok=True)
        (ipc_dir / "heartbeat.json").write_text(
            json.dumps(
                {
                    "status": "running",
                    "timestamp": time.time(),
                    "reaper_version": "7.86/x64",
                    "active_project_path": "C:/Songs/MeinSong.rpp",
                }
            ),
            encoding="utf-8",
        )

        stop = threading.Event()

        def fake_worker() -> None:
            while not stop.is_set():
                for jf in sorted(inbox.glob("*.json")):
                    job = json.loads(jf.read_text(encoding="utf-8"))
                    jf.unlink(missing_ok=True)
                    action = job["action"]
                    if action == "get_state_snapshot":
                        result = {
                            "state_hash": "1234",
                            "project": {"project_path": "C:/Songs/MeinSong.rpp", "bpm": 120},
                            "ui_context": {
                                "selected_tracks": ["{TR-1}"],
                                "time_selection": {"active": True, "start_sec": 4.0, "end_sec": 12.0},
                            },
                            "tracks": [
                                {"index": 0, "name": "[STAGE] Piano", "track_guid": "{TR-1}"},
                            ],
                        }
                    elif action == "commit_staged_tracks":
                        result = {
                            "committed_count": 1,
                            "committed_tracks": [
                                {"track_guid": "{TR-1}", "old_name": "[STAGE] Piano", "new_name": "Piano"}
                            ],
                        }
                    elif action == "rollback_last_turn":
                        result = {
                            "undone_steps": 2,
                            "turn_id": "dad-1234",
                            "message": "2 KI-Schritt(e) erfolgreich rückgängig gemacht.",
                        }
                    else:
                        result = {}
                    out_tmp = outbox / f"{job['job_id']}.json.tmp"
                    out_tmp.write_text(
                        json.dumps({"ok": True, "job_id": job["job_id"], "action": action, "result": result}),
                        encoding="utf-8",
                    )
                    os.replace(out_tmp, outbox / f"{job['job_id']}.json")
                time.sleep(0.01)

        t = threading.Thread(target=fake_worker, daemon=True)
        t.start()
        try:
            st = self._get_json("/api/status")
            self.assertTrue(st["connected"])
            self.assertEqual(st["project_name"], "MeinSong")
            self.assertEqual(st["staged_count"], 1)
            self.assertEqual(st["selected_track_names"], ["[STAGE] Piano"])

            commit = self._post_json("/api/commit")
            self.assertTrue(commit["ok"])
            self.assertEqual(commit["committed_count"], 1)

            rb = self._post_json("/api/rollback")
            self.assertTrue(rb["ok"])
            self.assertEqual(rb["undone_steps"], 2)
        finally:
            stop.set()
            t.join(timeout=2.0)

    def test_missing_opencode_binary_returns_friendly_german_message(self) -> None:
        os.environ.pop("REAPER_AGENT_RUNNER_MODE", None)
        runner = OpenCodeRunner(self.root, executable="nonexistent_opencode_binary_xyz")
        res = runner.run("Mach es wärmer")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "OPENCODE_NOT_FOUND")
        self.assertIn("OpenCode", res["reply"])

    def test_sidebar_job_cli_roundtrip(self) -> None:
        import subprocess
        import sys

        req_path = self.root / "sidebar_req.json"
        res_path = self.root / "sidebar_res.json"
        req_path.write_text(
            json.dumps({"prompt": "Mach die Drums druckvoller", "reaper_status": {"connected": True}}),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env["REAPER_AGENT_RUNNER_MODE"] = "mock"
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parent.parent / "app" / "sidebar_job.py"),
                "--req",
                str(req_path),
                "--res",
                str(res_path),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(res_path.is_file())
        parsed = json.loads(res_path.read_text(encoding="utf-8"))
        self.assertTrue(parsed["ok"])
        self.assertIn("druckvoller", parsed["reply"])
        self.assertEqual(parsed["session_id"], "ses_mock_001")
        self.assertGreater(len(parsed["trace"]), 0)

    def test_parse_opencode_json_line_variants(self) -> None:
        from app.agent_runner import parse_opencode_json_line

        e1 = parse_opencode_json_line(
            '{"type":"reasoning","sessionID":"ses_1","part":{"type":"reasoning","text":"Prüfe Hall"}}'
        )
        self.assertEqual(e1["kind"], "thinking")
        self.assertEqual(e1["session_id"], "ses_1")
        self.assertIn("Hall", e1["text"])

        e2 = parse_opencode_json_line(
            '{"type":"tool_use","sessionID":"ses_1","part":{"tool":"get_state_snapshot","state":{"status":"completed"}}}'
        )
        self.assertEqual(e2["kind"], "tool")
        self.assertIn("get_state_snapshot", e2["text"])

        e3 = parse_opencode_json_line(
            '{"type":"text","sessionID":"ses_1","part":{"type":"text","text":"Fertig!"}}'
        )
        self.assertEqual(e3["kind"], "text")
        self.assertEqual(e3["text"], "Fertig!")

    def test_sidebar_job_list_models(self) -> None:
        import subprocess
        import sys

        out_path = self.root / "models.json"
        env = os.environ.copy()
        env["REAPER_AGENT_RUNNER_MODE"] = "mock"
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve().parent.parent / "app" / "sidebar_job.py"),
                "--list-models",
                "--out",
                str(out_path),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertTrue(data["available"])
        self.assertIn("opencode-go/mock-fast", data["models"])


if __name__ == "__main__":
    unittest.main()
