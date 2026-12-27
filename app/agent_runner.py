"""OpenCode CLI wrapper for the REAPER sidebar & web harness.

Supports:
- Native `opencode.exe` resolution on Windows (avoids cmd.exe newline truncation)
- Dynamic model listing (`opencode models`) and `--model` forwarding
- Native OpenCode sessions (`--session <id>`)
- Live `--format json --thinking --auto` NDJSON streaming into a live status file
  so REAPER's ReaImGui sidebar displays live thinking & tool calls in real time
- Clean process-tree cancellation (`taskkill /T /F`)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

SYSTEM_PREAMBLE = (
    "Du bist ein freundlicher, handlungsorientierter Tonmeister-Assistent in REAPER "
    "für einen Musiker ohne Technik-Hintergrund. "
    "Führe den Wunsch des Musikers DIREKT aus (frage nur zurück, wenn etwas völlig "
    "unklar ist). Nutze ausschließlich die `reaper-agent` MCP-Tools (get_state_snapshot, "
    "get_track_midi, apply_param_patch, apply_stage_midi, analyze_audio, transcribe_stem). "
    "Nutze `get_track_midi(track_guid, start_sec, end_sec)` wenn du bestehende MIDI-Noten "
    "einer Spur lesen willst – lies niemals .rpp-Dateien direkt. "
    "Spickzettel REAPER Stock-Drums (ReaSynDr): Kick=36 (C2), Snare=38 (D2), "
    "Closed Hi-Hat=42 (F#2), Open Hi-Hat=46 (A#2), Crash=49 (C#3). "
    "Bearbeite KEINE Dateien im Projektordner, suche NICHT im Web und führe keine Shell-Befehle aus. "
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
        names = ", ".join(
            t.get("name") or f"Spur {t.get('index', 0) + 1}" for t in tracks[:12]
        )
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
    has_native_session: bool = False,
) -> str:
    parts = [
        f"AUFTRAG DES MUSIKERS (direkt in REAPER umsetzen):\n{user_message.strip()}",
    ]
    if not has_native_session:
        hist = _format_history(history)
        if hist:
            parts.append(hist)
    ctx = _format_context_hint(reaper_status)
    if ctx:
        parts.append(ctx)
    parts.append(SYSTEM_PREAMBLE.format(turn_id=turn_id))
    return "\n\n".join(parts)


def parse_opencode_json_line(line: str) -> dict[str, Any] | None:
    """Parse one NDJSON line emitted by `opencode run --format json --thinking`.

    Normalizes across OpenCode v1/v2 event schemas into:
      {"kind": "thinking"|"tool"|"text"|"meta", "text": str, "session_id": str|None}
    """
    stripped = strip_ansi(line).strip()
    if not stripped:
        return None
    if not stripped.startswith("{"):
        return {"kind": "text", "text": stripped, "session_id": None}

    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        return {"kind": "text", "text": stripped, "session_id": None}

    if not isinstance(obj, dict):
        return None

    session_id = (
        obj.get("sessionID")
        or obj.get("session_id")
        or (obj.get("part") or {}).get("sessionID")
        or (obj.get("part") or {}).get("session_id")
    )
    if session_id is not None:
        session_id = str(session_id)

    ev_type = str(obj.get("type") or "").lower()
    part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
    part_type = str(part.get("type") or "").lower()

    # Thinking / reasoning events
    if ev_type in ("reasoning", "thinking") or part_type in ("reasoning", "thinking"):
        txt = str(part.get("text") or obj.get("text") or obj.get("thinking") or "").strip()
        return {"kind": "thinking", "text": txt, "session_id": session_id}

    # Tool use / tool call events
    if "tool" in ev_type or "tool" in part_type:
        tool_name = str(
            part.get("tool")
            or part.get("name")
            or obj.get("tool")
            or obj.get("name")
            or "tool"
        )
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        status = str(state.get("status") or obj.get("status") or "").strip()
        title = str(state.get("title") or "").strip()
        label = tool_name
        if title:
            label = f"{tool_name}: {title}"
        elif status:
            label = f"{tool_name} ({status})"
        return {"kind": "tool", "text": label, "session_id": session_id}

    # Assistant text output
    if ev_type in ("text", "message", "assistant") or part_type == "text":
        txt = str(part.get("text") or obj.get("text") or obj.get("content") or "")
        return {"kind": "text", "text": txt, "session_id": session_id}

    # Metadata / step events (capture session_id if present)
    if session_id:
        return {"kind": "meta", "text": "", "session_id": session_id}
    return None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    with tmp.open("wb") as fh:
        fh.write(data)
        fh.flush()
    os.replace(tmp, path)


class OpenCodeRunner:
    """Runs `opencode run --format json --thinking` headlessly (OpenCode Go)."""

    def __init__(
        self,
        root_dir: Path | str,
        *,
        executable: str | None = None,
        timeout_sec: float = 420.0,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.executable = (
            executable or os.environ.get("REAPER_AGENT_OPENCODE_BIN") or "opencode"
        )
        self.timeout_sec = float(timeout_sec)

    def _resolve_executable(self) -> str | None:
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

    def list_models(self) -> list[str]:
        """Return available model IDs from `opencode models`."""
        if os.environ.get("REAPER_AGENT_RUNNER_MODE") == "mock":
            return ["opencode-go/mock-fast", "opencode-go/mock-pro"]
        resolved = self._resolve_executable()
        if not resolved:
            return []
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                [resolved, "models"],
                cwd=str(self.root_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15.0,
                creationflags=creationflags,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode != 0:
            return []
        models: list[str] = []
        for ln in (proc.stdout or "").splitlines():
            clean = strip_ansi(ln).strip()
            if clean and "/" in clean and " " not in clean:
                models.append(clean)
        return models

    def run(
        self,
        user_message: str,
        *,
        reaper_status: dict[str, Any] | None = None,
        history: list[dict[str, Any]] | None = None,
        model: str | None = None,
        session_id: str | None = None,
        cancel_flag_path: Path | None = None,
        live_status_path: Path | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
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
            trace = [
                {"kind": "thinking", "text": "Prüfe das Projekt und plane die Anpassung."},
                {"kind": "tool", "text": "get_state_snapshot (ok)"},
            ]
            return {
                "ok": True,
                "turn_id": turn_id,
                "session_id": session_id or "ses_mock_001",
                "model": model or "(Standard)",
                "engine": "mock",
                "reply": f"Verstanden! Ich habe deinen Wunsch umgesetzt: „{clean_msg}“. Hör gern mal rein!",
                "trace": trace,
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
            has_native_session=bool(session_id),
        )
        if resolved.lower().endswith((".cmd", ".bat")):
            full_prompt = re.sub(r"[\r\n]+", " | ", full_prompt)

        cmd = [resolved, "run", "--agent", "reaper-assistant", "--format", "json", "--thinking", "--auto"]
        if model and model.strip() and model.strip() != "(Standard)":
            cmd.extend(["--model", model.strip()])
        if session_id and session_id.strip():
            cmd.extend(["--session", session_id.strip()])
        cmd.append(full_prompt)

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                cmd,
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

        text_parts: list[str] = []
        trace_events: list[dict[str, str]] = []
        err_buf: list[str] = []
        captured_session: list[str | None] = [session_id]
        current_step: list[str] = ["Starte OpenCode…"]
        state_lock = threading.Lock()

        def _flush_live() -> None:
            if live_status_path is None:
                return
            with state_lock:
                payload = {
                    "status": "running",
                    "session_id": captured_session[0],
                    "current_step": current_step[0],
                    "events": trace_events[-20:],
                    "partial_text": "".join(text_parts)[-600:],
                }
            try:
                _write_json_atomic(live_status_path, payload)
            except OSError:
                pass

        _flush_live()

        def _read_stdout() -> None:
            assert proc.stdout is not None
            try:
                for raw_line in proc.stdout:
                    ev = parse_opencode_json_line(raw_line)
                    if not ev:
                        continue
                    with state_lock:
                        if ev.get("session_id"):
                            captured_session[0] = ev["session_id"]
                        kind = ev["kind"]
                        txt = ev.get("text") or ""
                        if kind == "thinking" and txt:
                            # Merge consecutive thinking chunks cleanly
                            if trace_events and trace_events[-1]["kind"] == "thinking":
                                trace_events[-1]["text"] += txt
                            else:
                                trace_events.append({"kind": "thinking", "text": txt})
                            current_step[0] = "Denke nach…"
                        elif kind == "tool" and txt:
                            # Avoid duplicating identical consecutive tool updates
                            if not (
                                trace_events
                                and trace_events[-1]["kind"] == "tool"
                                and trace_events[-1]["text"] == txt
                            ):
                                trace_events.append({"kind": "tool", "text": txt})
                            current_step[0] = f"Tool: {txt}"
                        elif kind == "text" and txt:
                            text_parts.append(txt)
                            current_step[0] = "Formuliere Antwort…"
                    if on_event is not None:
                        try:
                            on_event(ev)
                        except Exception:  # noqa: BLE001
                            pass
                    _flush_live()
            finally:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

        def _read_stderr() -> None:
            assert proc.stderr is not None
            try:
                err_buf.append(proc.stderr.read())
            finally:
                try:
                    proc.stderr.close()
                except OSError:
                    pass

        t_out = threading.Thread(target=_read_stdout, daemon=True)
        t_err = threading.Thread(target=_read_stderr, daemon=True)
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

        if live_status_path is not None:
            try:
                live_status_path.unlink(missing_ok=True)
            except OSError:
                pass

        if cancelled:
            return {
                "ok": False,
                "error_code": "CANCELLED",
                "turn_id": turn_id,
                "session_id": captured_session[0],
                "trace": trace_events[-20:],
                "reply": "Anfrage wurde abgebrochen.",
            }

        if timed_out:
            return {
                "ok": False,
                "error_code": "AGENT_TIMEOUT",
                "turn_id": turn_id,
                "session_id": captured_session[0],
                "trace": trace_events[-20:],
                "reply": (
                    "Das hat leider zu lange gedauert. Versuch es mit einem schnelleren "
                    "Modell im Dropdown oder einem kürzeren markierten Zeitbereich."
                ),
            }

        reply_clean = strip_ansi("".join(text_parts)).strip()
        stderr_clean = strip_ansi("".join(err_buf)).strip()

        if proc.returncode != 0 and not reply_clean:
            detail = stderr_clean or f"Exit-Code {proc.returncode}"
            return {
                "ok": False,
                "error_code": "AGENT_ERROR",
                "turn_id": turn_id,
                "session_id": captured_session[0],
                "trace": trace_events[-20:],
                "reply": (
                    "Die KI konnte die Anfrage gerade nicht abschließen. "
                    f"Hinweis: {detail[:260]}"
                ),
            }

        return {
            "ok": True,
            "turn_id": turn_id,
            "session_id": captured_session[0],
            "model": model or "(Standard)",
            "engine": "opencode",
            "reply": reply_clean or "Fertig! Hör gern einmal in REAPER rein.",
            "trace": trace_events[-20:],
        }
