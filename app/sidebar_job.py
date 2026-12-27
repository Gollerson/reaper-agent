"""Async one-shot job runner invoked by reaper/ai_sidebar.lua via pythonw.exe.

Supports:
- Running a single OpenCode prompt with live JSON event streaming (`--live`),
  model forwarding, native OpenCode session continuity, and cancellation (`--cancel`)
- Refreshing the cached OpenCode model list (`--list-models --out <path>`)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.agent_runner import OpenCodeRunner  # noqa: E402


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Execute one REAPER sidebar AI request.")
    parser.add_argument("--list-models", action="store_true", help="Write available OpenCode models JSON.")
    parser.add_argument("--out", default=None, help="Output JSON path for --list-models.")
    parser.add_argument("--req", default=None, help="Input request JSON file path.")
    parser.add_argument("--res", default=None, help="Output response JSON file path.")
    parser.add_argument("--cancel", default=None, help="Optional cancel flag file path.")
    parser.add_argument("--live", default=None, help="Optional live progress JSON file path.")
    args = parser.parse_args()

    runner = OpenCodeRunner(ROOT_DIR)

    if args.list_models:
        if not args.out:
            raise SystemExit("--out is required with --list-models")
        avail = runner.check_available()
        models = runner.list_models() if avail.get("available") else []
        _write_json_atomic(
            Path(args.out),
            {
                "ok": True,
                "available": bool(avail.get("available")),
                "engine": avail.get("engine"),
                "models": models,
            },
        )
        return

    if not args.req or not args.res:
        raise SystemExit("--req and --res are required")

    req_path = Path(args.req)
    res_path = Path(args.res)
    cancel_path = Path(args.cancel) if args.cancel else None
    live_path = Path(args.live) if args.live else None

    try:
        raw = req_path.read_text(encoding="utf-8")
        req = json.loads(raw)
        if not isinstance(req, dict):
            raise ValueError("Request JSON must be an object")
    except Exception as exc:  # noqa: BLE001
        _write_json_atomic(
            res_path,
            {
                "ok": False,
                "error_code": "INVALID_REQUEST",
                "reply": f"Konnte Anfrage nicht lesen: {exc}",
            },
        )
        return

    prompt = str(req.get("prompt") or "")
    reaper_status = req.get("reaper_status")
    if not isinstance(reaper_status, dict):
        reaper_status = None
    history = req.get("history")
    if not isinstance(history, list):
        history = None
    model = req.get("model")
    if model is not None:
        model = str(model)
    session_id = req.get("session_id")
    if session_id is not None:
        session_id = str(session_id)

    result = runner.run(
        prompt,
        reaper_status=reaper_status,
        history=history,
        model=model,
        session_id=session_id,
        cancel_flag_path=cancel_path,
        live_status_path=live_path,
    )
    _write_json_atomic(res_path, result)
    if cancel_path is not None:
        cancel_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
