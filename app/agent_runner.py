"""Swappable headless agent runner for the Dad-friendly REAPER harness.

Default backend uses the local OpenCode CLI (`opencode run ...`) backed by the
user's OpenCode Go subscription and the repo's preconfigured `opencode.json`
MCP server (`reaper-agent`).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

SYSTEM_PREAMBLE = (
    "Du bist ein freundlicher, handlungsorientierter Tonmeister-Assistent in REAPER "
    "für einen Musiker ohne Technik-Hintergrund. "
    "Führe den Wunsch des Musikers DIREKT aus (frage nur zurück, wenn etwas völlig "
    "unklar ist). Nutze ausschließlich die `reaper-agent` MCP-Tools (get_state_snapshot, "
    "apply_param_patch, apply_stage_midi, analyze_audio, transcribe_stem). "
    "Bearbeite KEINE Dateien im Projektordner und führe keine Shell-Befehle aus. "
    "Verwende für alle schreibenden Änderungen dieselbe turn_id: {turn_id}. "
    "Rufe analyze_audio höchstens 2-mal pro Anfrage auf (max. 1x vorher, 1x nachher) – "
    "keine langen Diagnose- oder Render-Schleifen! "
    "Antworte dem Musiker danach auf einfachem, freundlichem Deutsch in 2 bis 4 "
    "kurzen Sätzen OHNE Fachjargon, OHNE JSON, OHNE GUIDs und OHNE Dateipfade."
)


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def _format_context_hint(reaper_status: dict[str, Any] | None) -> str:
    if not reaper_status or not reaper_status.get("connected"):
        return ""
    lines: list[str] = ["Aktueller REAPER-Kontext:"]
    tracks = reaper_status.get("tracks") or []
    if tracks:
        names = ", ".join(t.get("name") or f"Spur {t.get('index', 0) + 1}" for t in tracks[:12])
        lines.append(f"- Spuren ({len(tracks)}): {names}")
    sel_tracks = reaper_status.get("selected_track_names") or []
    if sel_tracks:
        lines.append(f"- Ausgewählte Spur(en): {', '.join(sel_tracks)}")
    ts = reaper_status.get("time_selection") or {}
    if ts.get("active"):
        lines.append(
            f"- Markierter Zeitbereich: {ts.get('start_sec', 0):.2f}s bis {ts.get('end_sec', 0):.2f}s"
        )
    return "\n".join(lines)


def _format_history(history: list[dict[str, Any]] | None, max_turns: int = 8) -> str:
    if not history:
        return ""
    filtered = [
        m
        for m in history
        if isinstance(m, dict)
        and m.get("role") in ("user", "ai")
        and str(m.get("text") or "").strip()
    ]
    if not filtered:
        return ""
    recent = filtered[-max_turns:]
    lines = ["Bisheriger Gesprächsverlauf (für Rückfragen wie „Ja mach das“):"]
    for m in recent:
        who = "Musiker" if m["role"] == "user" else "Assistent"
        txt = str(m["text"]).strip()
        if len(txt) > 500:
            txt = txt[:500] + "…"
        lines.append(f"- {who}: {txt}")
    return "\n".join(lines)


def build_agent_prompt(
    user_message: str,
    *,
    turn_id: str,
    reaper_status: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
) -> str:
    parts = [
        f"AUFTRAG DES MUSIKERS (direkt in REAPER umsetzen):\n{user_message.strip()}",
    ]
    hist = _format_history(history)
    if hist:
        parts.append(hist)
    ctx = _format_context_hint(reaper_status)
    if ctx:
        parts.append(ctx)
    parts.append(SYSTEM_PREAMBLE.format(turn_id=turn_id))
    return "\n\n".join(parts)


class OpenCodeRunner:
    """Runs `opencode run` headlessly in the workspace directory (OpenCode Go)."""

    def __init__(
        self,
        root_dir: Path | str,
        *,
        executable: str | None = None,
        timeout_sec: float = 180.0,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.executable = executable or os.environ.get("REAPER_AGENT_OPENCODE_BIN") or "opencode"
        self.timeout_sec = float(timeout_sec)

    def _resolve_executable(self) -> str | None:
        # On Windows, npm installs a `.cmd` wrapper that delegates to the native
        # `opencode.exe`. Invoking `.cmd` directly truncates multiline arguments
        # at the first newline inside cmd.exe, so resolve the native `.exe` first!
        if os.name == "nt" and self.executable.lower() == "opencode":
            direct_exe = shutil.which("opencode.exe")
            if direct_exe:
                return direct_exe
            cmd_shim = shutil.which("opencode.cmd")
            if cmd_shim:
                native_exe = (
                    Path(cmd_shim).parent
                    / "node_modules"
                    / "@opencode"
                    / "cli"
                    / "bin"
                    / "opencode.exe"
                )
                if native_exe.is_file():
                    return str(native_exe)
                return cmd_shim
            return shutil.which("opencode")
        return shutil.which(self.executable)

    def check_available(self) -> dict[str, Any]:
        if os.environ.get("REAPER_AGENT_RUNNER_MODE") == "mock":
            return {"available": True, "engine": "mock", "path": "mock"}
        resolved = self._resolve_executable()
        return {
            "available": resolved is not None,
            "engine": "opencode",
            "path": resolved,
            "install_hint": (
                "OpenCode CLI ist auf diesem PC noch nicht installiert. "
                "Einmalig installieren und mit deinem OpenCode-Go-Konto anmelden."
            )
            if resolved is None
            else None,
        }

    def run(
        self,
        user_message: str,
        *,
        reaper_status: dict[str, Any] | None = None,
        history: list[dict[str, Any]] | None = None,
        cancel_flag_path: Path | None = None,
    ) -> dict[str, Any]:
        clean_msg = (user_message or "").strip()
        if not clean_msg:
            return {
                "ok": False,
                "error_code": "EMPTY_PROMPT",
                "reply": "Bitte gib kurz ein, was ich in REAPER für dich machen soll.",
            }

        turn_id = f"dad-{uuid.uuid4().hex[:8]}"

        if os.environ.get("REAPER_AGENT_RUNNER_MODE") == "mock":
            return {
                "ok": True,
                "turn_id": turn_id,
                "engine": "mock",
                "reply": f"Verstanden! Ich habe deinen Wunsch umgesetzt: „{clean_msg}“. Hör gern mal rein!",
            }

        resolved = self._resolve_executable()
        if not resolved:
            return {
                "ok": False,
                "error_code": "OPENCODE_NOT_FOUND",
                "turn_id": turn_id,
                "reply": (
                    "Die KI-Engine (OpenCode) ist auf diesem PC noch nicht installiert. "
                    "Bitte einmalig OpenCode CLI installieren und mit OpenCode Go anmelden."
                ),
            }

        full_prompt = build_agent_prompt(
            clean_msg,
            turn_id=turn_id,
            reaper_status=reaper_status,
            history=history,
        )
        if resolved.lower().endswith((".cmd", ".bat")):
            # cmd.exe truncates CLI arguments at newlines; flatten if using a batch shim.
            full_prompt = re.sub(r"[\r\n]+", " | ", full_prompt)

        # Hide console window on Windows when launched from pythonw.exe
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        import threading
        import time

        try:
            proc = subprocess.Popen(
                [resolved, "run", full_prompt],
                cwd=str(self.root_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except OSError as exc:
            return {
                "ok": False,
                "error_code": "AGENT_LAUNCH_ERROR",
                "turn_id": turn_id,
                "reply": f"Konnte OpenCode nicht starten: {exc}",
            }

        out_buf: list[str] = []
        err_buf: list[str] = []

        def _drain(stream: Any, target: list[str]) -> None:
            try:
                target.append(stream.read())
            finally:
                try:
                    stream.close()
                except OSError:
                    pass

        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)
        t_out.start()
        t_err.start()

        def _kill_tree(pid: int) -> None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pid)],
                    capture_output=True,
                    creationflags=creationflags,
                    check=False,
                )
            else:
                proc.kill()

        deadline = time.monotonic() + self.timeout_sec
        cancelled = False
        timed_out = False
        while proc.poll() is None:
            if cancel_flag_path is not None and cancel_flag_path.exists():
                cancelled = True
                _kill_tree(proc.pid)
                break
            if time.monotonic() > deadline:
                timed_out = True
                _kill_tree(proc.pid)
                break
            time.sleep(0.15)

        t_out.join(timeout=3.0)
        t_err.join(timeout=3.0)

        if cancelled:
            return {
                "ok": False,
                "error_code": "CANCELLED",
                "turn_id": turn_id,
                "reply": "Anfrage wurde abgebrochen.",
            }

        if timed_out:
            return {
                "ok": False,
                "error_code": "AGENT_TIMEOUT",
                "turn_id": turn_id,
                "reply": (
                    "Das hat leider zu lange gedauert. Versuch es am besten mit einem "
                    "kürzeren markierten Zeitbereich in REAPER."
                ),
            }

        stdout_clean = strip_ansi("".join(out_buf)).strip()
        stderr_clean = strip_ansi("".join(err_buf)).strip()

        if proc.returncode != 0:
            detail = stderr_clean or stdout_clean or f"Exit-Code {proc.returncode}"
            return {
                "ok": False,
                "error_code": "AGENT_ERROR",
                "turn_id": turn_id,
                "reply": (
                    "Die KI konnte die Anfrage gerade nicht abschließen. "
                    f"Hinweis: {detail[:260]}"
                ),
            }

        reply_text = stdout_clean or "Fertig! Hör gern einmal in REAPER rein."
        return {
            "ok": True,
            "turn_id": turn_id,
            "engine": "opencode",
            "reply": reply_text,
        }
