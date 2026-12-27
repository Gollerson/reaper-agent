"""Local Dad-friendly German Web UI server for the REAPER AI Assistant.

Binds strictly to 127.0.0.1:8765 using Python stdlib ThreadingHTTPServer (zero
extra packages). Uses the existing REAPER IPC worker for live status, 1-click
Commit, and 1-click Rollback, and delegates natural-language requests to
OpenCodeRunner (`opencode run` with OpenCode Go).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.agent_runner import OpenCodeRunner  # noqa: E402
from bridge.ipc_client import IpcError, ReaperIpcClient  # noqa: E402
from bridge.service import ReaperBridgeService  # noqa: E402

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
STATIC_HTML = Path(__file__).resolve().parent / "static" / "index.html"

logger = logging.getLogger("app.web_harness")


class HarnessState:
    """Thread-safe controller backing the HTTP API."""

    def __init__(self, root_dir: Path | str, runner: OpenCodeRunner | None = None) -> None:
        self.root_dir = Path(root_dir)
        self.ipc = ReaperIpcClient(self.root_dir, default_timeout_sec=10.0)
        self.service = ReaperBridgeService(self.ipc)
        self.runner = runner or OpenCodeRunner(self.root_dir)
        self._chat_lock = threading.Lock()
        self._history: list[dict[str, str]] = []

    def get_status(self) -> dict[str, Any]:
        engine_info = self.runner.check_available()
        try:
            hb = self.ipc.check_heartbeat()
        except IpcError:
            return {
                "ok": True,
                "connected": False,
                "reaper_version": None,
                "project_name": None,
                "track_count": 0,
                "staged_count": 0,
                "selected_track_names": [],
                "time_selection": {"active": False, "start_sec": 0, "end_sec": 0},
                "tracks": [],
                "engine": engine_info,
            }

        snap_resp = self.service.get_state_snapshot(include_items=False, timeout_sec=5.0)
        tracks: list[dict[str, Any]] = []
        selected_names: list[str] = []
        time_sel: dict[str, Any] = {"active": False, "start_sec": 0, "end_sec": 0}
        staged_count = 0
        project_path = str(hb.get("active_project_path") or "")

        if snap_resp.get("ok"):
            res = snap_resp["result"]
            proj = res.get("project") or {}
            project_path = str(proj.get("project_path") or project_path)
            ui = res.get("ui_context") or {}
            time_sel = ui.get("time_selection") or time_sel
            sel_set = set(ui.get("selected_tracks") or [])
            for tr in res.get("tracks") or []:
                name = str(tr.get("name") or "")
                if name.startswith("[STAGE] "):
                    staged_count += 1
                if tr.get("track_guid") in sel_set:
                    selected_names.append(name or f"Spur {int(tr.get('index', 0)) + 1}")
                tracks.append(
                    {
                        "index": tr.get("index"),
                        "name": name,
                        "track_guid": tr.get("track_guid"),
                        "staged": name.startswith("[STAGE] "),
                    }
                )

        project_name = Path(project_path).stem if project_path else "Unbenanntes Projekt"
        return {
            "ok": True,
            "connected": True,
            "reaper_version": hb.get("reaper_version"),
            "project_name": project_name,
            "track_count": len(tracks),
            "staged_count": staged_count,
            "selected_track_names": selected_names,
            "time_selection": time_sel,
            "tracks": tracks,
            "engine": engine_info,
        }

    def commit_stage(self) -> dict[str, Any]:
        try:
            resp = self.ipc.send_job(
                "commit_staged_tracks",
                {},
                description="KI-Entwurf übernehmen",
                timeout_sec=10.0,
            )
        except IpcError as exc:
            return {
                "ok": False,
                "message": f"REAPER ist nicht erreichbar: {exc}",
            }

        if not resp.get("ok"):
            return {
                "ok": False,
                "message": str(resp.get("error") or "Übernehmen fehlgeschlagen."),
            }

        count = int(resp.get("result", {}).get("committed_count", 0))
        if count == 0:
            return {
                "ok": True,
                "committed_count": 0,
                "message": "Alle Änderungen sind bereits übernommen (keine offenen [STAGE]-Spuren).",
            }
        return {
            "ok": True,
            "committed_count": count,
            "message": f"{count} Entwurfsspur(en) dauerhaft übernommen!",
        }

    def rollback_turn(self) -> dict[str, Any]:
        try:
            resp = self.ipc.send_job("rollback_last_turn", {}, timeout_sec=10.0)
        except IpcError as exc:
            return {
                "ok": False,
                "message": f"REAPER ist nicht erreichbar: {exc}",
            }

        if not resp.get("ok"):
            return {
                "ok": False,
                "message": str(resp.get("error") or "Rückgängig fehlgeschlagen."),
            }

        res = resp.get("result") or {}
        return {
            "ok": True,
            "undone_steps": int(res.get("undone_steps", 0)),
            "turn_id": res.get("turn_id"),
            "message": str(res.get("message") or "Rückgängig ausgeführt."),
        }

    def chat(self, prompt: str) -> dict[str, Any]:
        if not self._chat_lock.acquire(blocking=False):
            return {
                "ok": False,
                "error_code": "BUSY",
                "reply": "Ich arbeite gerade noch an deiner letzten Anfrage – einen kurzen Moment bitte.",
            }
        try:
            status = self.get_status()
            if not status.get("connected") and os.environ.get("REAPER_AGENT_RUNNER_MODE") != "mock":
                return {
                    "ok": False,
                    "error_code": "WORKER_NOT_RUNNING",
                    "reply": "REAPER scheint gerade nicht offen zu sein. Bitte öffne zuerst REAPER.",
                }
            res = self.runner.run(
                prompt,
                reaper_status=status,
                history=list(self._history),
            )
            if res.get("ok"):
                self._history.append({"role": "user", "text": prompt.strip()})
                self._history.append({"role": "ai", "text": str(res.get("reply") or "")})
                self._history = self._history[-12:]
            return res
        finally:
            self._chat_lock.release()


def create_server(
    root_dir: Path | str,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    runner: OpenCodeRunner | None = None,
) -> ThreadingHTTPServer:
    state = HarnessState(root_dir, runner=runner)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug(format, *args)

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Expected JSON object")
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/index.html"):
                html = STATIC_HTML.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(html)
                return
            if self.path == "/api/status":
                self._send_json(state.get_status())
                return
            self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/commit":
                self._send_json(state.commit_stage())
                return
            if self.path == "/api/rollback":
                self._send_json(state.rollback_turn())
                return
            if self.path == "/api/chat":
                try:
                    data = self._read_json()
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(
                        {"ok": False, "error_code": "INVALID_JSON", "reply": str(exc)},
                        status=HTTPStatus.BAD_REQUEST,
                    )
                    return
                res = state.chat(str(data.get("prompt") or ""))
                self._send_json(res)
                return
            self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    return ThreadingHTTPServer((host, port), Handler)


def _is_already_running(host: str, port: int) -> bool:
    url = f"http://{host}:{port}/api/status"
    try:
        with urllib.request.urlopen(url, timeout=0.6) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Run local REAPER KI-Assistent Web UI.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open browser window (reuses existing server if already running).",
    )
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    if args.open and _is_already_running(args.host, args.port):
        webbrowser.open(url)
        return

    root = Path(os.environ.get("REAPER_AGENT_ROOT") or ROOT_DIR)
    server = create_server(root, host=args.host, port=args.port)
    if args.open:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
