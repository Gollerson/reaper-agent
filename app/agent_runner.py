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
    "Du bist ein freundlicher, geduldiger Tonmeister-Assistent in REAPER für einen "
    "Musiker ohne Technik-Hintergrund. "
    "Nutze ausschließlich die `reaper-agent` MCP-Tools (get_state_snapshot, "
    "apply_param_patch, apply_stage_midi, analyze_audio, transcribe_stem). "
    "Bearbeite KEINE Dateien im Projektordner und führe keine Shell-Befehle aus. "
    "Verwende für alle schreibenden Änderungen dieselbe turn_id: {turn_id}. "
    "Prüfe klangliche Änderungen kurz mit analyze_audio. "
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


def build_agent_prompt(
    user_message: str,
    *,
    turn_id: str,
    reaper_status: dict[str, Any] | None = None,
) -> str:
    parts = [SYSTEM_PREAMBLE.format(turn_id=turn_id)]
    ctx = _format_context_hint(reaper_status)
    if ctx:
        parts.append(ctx)
    parts.append(f"Wunsch des Musikers:\n{user_message.strip()}")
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
        # On Windows, npm installs an extensionless POSIX shell script `opencode`
        # alongside `opencode.cmd`. Prefer `.exe`/`.cmd` so subprocess.run never
        # hits WinError 193 on the POSIX shim.
        if os.name == "nt" and self.executable.lower() == "opencode":
            for cand in ("opencode.exe", "opencode.cmd", "opencode"):
                found = shutil.which(cand)
                if found:
                    return found
            return None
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
        )

        # Hide console window on Windows when launched from pythonw.exe
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                [resolved, "run", full_prompt],
                cwd=str(self.root_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_sec,
                creationflags=creationflags,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error_code": "AGENT_TIMEOUT",
                "turn_id": turn_id,
                "reply": (
                    "Das hat leider zu lange gedauert. Versuch es am besten mit einem "
                    "kürzeren markierten Zeitbereich in REAPER."
                ),
            }
        except OSError as exc:
            return {
                "ok": False,
                "error_code": "AGENT_LAUNCH_ERROR",
                "turn_id": turn_id,
                "reply": f"Konnte OpenCode nicht starten: {exc}",
            }

        stdout_clean = strip_ansi(proc.stdout or "").strip()
        stderr_clean = strip_ansi(proc.stderr or "").strip()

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
