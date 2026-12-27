"""Async one-shot job runner invoked by reaper/ai_sidebar.lua via pythonw.exe.

Reads a JSON request file, runs OpenCodeRunner (OpenCode Go + MCP), and writes
the result atomically to the requested response JSON path so REAPER's ReaImGui
UI never blocks.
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
    parser.add_argument("--req", required=True, help="Input request JSON file path.")
    parser.add_argument("--res", required=True, help="Output response JSON file path.")
    parser.add_argument("--cancel", default=None, help="Optional cancel flag file path.")
    args = parser.parse_args()

    req_path = Path(args.req)
    res_path = Path(args.res)
    cancel_path = Path(args.cancel) if args.cancel else None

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

    runner = OpenCodeRunner(ROOT_DIR)
    result = runner.run(
        prompt,
        reaper_status=reaper_status,
        history=history,
        cancel_flag_path=cancel_path,
    )
    _write_json_atomic(res_path, result)
    if cancel_path is not None:
        cancel_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
