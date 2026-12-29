"""Core service layer for Phase 2 REAPER MCP primitives.

Encapsulates validation, .mid SMF parsing, and structured error mapping so the
logic is cleanly unit-testable without running an MCP stdio loop.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from bridge.ipc_client import (
    IpcError,
    JobTimeoutError,
    ReaperExecutionError,
    ReaperIpcClient,
    WorkerNotRunningError,
)
from bridge.midi_parser import parse_midi_file

logger = logging.getLogger(__name__)


def _error_response(error_code: str, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "error_code": error_code,
        "error": message,
    }
    payload.update(extra)
    return payload


def _map_ipc_error(exc: IpcError) -> dict[str, Any]:
    if isinstance(exc, WorkerNotRunningError):
        return _error_response("WORKER_NOT_RUNNING", str(exc))
    if isinstance(exc, JobTimeoutError):
        return _error_response("JOB_TIMEOUT", str(exc))
    if isinstance(exc, ReaperExecutionError):
        return exc.response
    return _error_response("IPC_ERROR", str(exc))


_MAX_KEPT_RENDERS = 50
_VALID_RENDER_MODES = frozenset(
    {"master", "track_post_fx", "track_pre_fx", "track_ab"}
)


def _sanitize_render_id(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", raw.strip())
    if not cleaned:
        raise ValueError("render_id must contain at least one alphanumeric character")
    return cleaned


class ReaperBridgeService:
    """Thin Python façade over the REAPER Lua worker IPC protocol."""

    def __init__(self, ipc_client: ReaperIpcClient) -> None:
        self.ipc_client = ipc_client

    def get_state_snapshot(
        self,
        *,
        include_fx_params: bool | None = None,
        track_guids: list[str] | None = None,
        fx_guids: list[str] | None = None,
        param_query: str | None = None,
        include_items: bool = True,
        include_empty_params: bool = False,
        max_items_per_track: int = 50,
        max_params_per_fx: int = 128,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "include_items": bool(include_items),
            "include_empty_params": bool(include_empty_params),
            "max_items_per_track": int(max_items_per_track),
            "max_params_per_fx": int(max_params_per_fx),
        }
        if include_fx_params is not None:
            params["include_fx_params"] = bool(include_fx_params)
        if track_guids:
            params["track_guids"] = list(track_guids)
        if fx_guids:
            params["fx_guids"] = list(fx_guids)
        if param_query:
            params["param_query"] = str(param_query)

        try:
            return self.ipc_client.send_job(
                "get_state_snapshot",
                params,
                timeout_sec=timeout_sec,
            )
        except IpcError as exc:
            logger.warning("get_state_snapshot IPC failure: %s", exc)
            return _map_ipc_error(exc)

    def get_track_midi(
        self,
        track_guid: str,
        *,
        start_sec: float | None = None,
        end_sec: float | None = None,
        max_notes: int = 400,
        include_ccs: bool = False,
        include_muted: bool = False,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(track_guid, str) or not track_guid.strip():
            return _error_response("INVALID_PARAMS", "'track_guid' must be a non-empty string.")
        if start_sec is not None and end_sec is not None and float(end_sec) < float(start_sec):
            return _error_response("INVALID_PARAMS", "'end_sec' must be >= 'start_sec'.")

        params: dict[str, Any] = {
            "track_guid": track_guid.strip(),
            "max_notes": int(max_notes),
            "include_ccs": bool(include_ccs),
            "include_muted": bool(include_muted),
        }
        if start_sec is not None:
            params["start_sec"] = float(start_sec)
        if end_sec is not None:
            params["end_sec"] = float(end_sec)

        try:
            return self.ipc_client.send_job(
                "get_track_midi",
                params,
                timeout_sec=timeout_sec,
            )
        except IpcError as exc:
            logger.warning("get_track_midi IPC failure: %s", exc)
            return _map_ipc_error(exc)

    def apply_param_patch(
        self,
        patches: list[dict[str, Any]],
        *,
        expected_state_hash: str | None = None,
        hash_scope: dict[str, Any] | None = None,
        epsilon: float = 1e-4,
        turn_id: str | None = None,
        description: str | None = None,
        expected_project_path: str | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        if not isinstance(patches, list) or len(patches) == 0:
            return _error_response(
                "INVALID_PARAMS",
                "'patches' must be a non-empty list of patch objects.",
            )
        if epsilon < 0:
            return _error_response(
                "INVALID_PARAMS",
                f"'epsilon' must be >= 0, got {epsilon}.",
            )

        params: dict[str, Any] = {
            "patches": patches,
            "epsilon": float(epsilon),
        }
        if expected_state_hash is not None:
            params["expected_state_hash"] = str(expected_state_hash)
        if hash_scope is not None:
            params["hash_scope"] = dict(hash_scope)

        try:
            return self.ipc_client.send_job(
                "apply_param_patch",
                params,
                turn_id=turn_id,
                description=description or f"Patch {len(patches)} param(s)",
                expected_project_path=expected_project_path,
                timeout_sec=timeout_sec,
            )
        except IpcError as exc:
            logger.warning("apply_param_patch IPC failure: %s", exc)
            return _map_ipc_error(exc)

    def apply_stage_midi(
        self,
        stage_name: str,
        *,
        start_sec: float = 0.0,
        duration_sec: float | None = None,
        midi_path: str | None = None,
        notes: list[dict[str, Any]] | None = None,
        ccs: list[dict[str, Any]] | None = None,
        pitch_bends: list[dict[str, Any]] | None = None,
        route_to_track_guid: str | None = None,
        replace_existing: bool = True,
        turn_id: str | None = None,
        description: str | None = None,
        expected_project_path: str | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        clean_name = (stage_name or "").strip()
        if not clean_name:
            return _error_response(
                "INVALID_PARAMS",
                "'stage_name' must be a non-empty string.",
            )
        if start_sec < 0:
            return _error_response(
                "INVALID_PARAMS",
                f"'start_sec' must be >= 0, got {start_sec}.",
            )

        merged_notes: list[dict[str, Any]] = []
        merged_ccs: list[dict[str, Any]] = []
        merged_pbs: list[dict[str, Any]] = []
        effective_duration = duration_sec

        if midi_path:
            mp = Path(midi_path)
            if not mp.is_file():
                return _error_response(
                    "MIDI_FILE_NOT_FOUND",
                    f"MIDI file does not exist: {mp}",
                )
            try:
                parsed = parse_midi_file(mp)
            except (OSError, ValueError) as exc:
                return _error_response(
                    "MIDI_PARSE_ERROR",
                    f"Failed to parse MIDI file {mp}: {exc}",
                )
            merged_notes.extend(parsed["notes"])
            merged_ccs.extend(parsed["ccs"])
            merged_pbs.extend(parsed["pitch_bends"])
            if effective_duration is None:
                effective_duration = parsed["duration_sec"]

        if notes:
            merged_notes.extend(notes)
        if ccs:
            merged_ccs.extend(ccs)
        if pitch_bends:
            merged_pbs.extend(pitch_bends)

        if not midi_path and not merged_notes and not merged_ccs and not merged_pbs:
            return _error_response(
                "INVALID_PARAMS",
                "Provide 'midi_path' or at least one event in 'notes', 'ccs', or 'pitch_bends'.",
            )

        params: dict[str, Any] = {
            "stage_name": clean_name,
            "start_sec": float(start_sec),
            "notes": merged_notes,
            "ccs": merged_ccs,
            "pitch_bends": merged_pbs,
            "replace_existing": bool(replace_existing),
        }
        if effective_duration is not None:
            params["duration_sec"] = float(effective_duration)
        if route_to_track_guid:
            params["route_to_track_guid"] = str(route_to_track_guid)

        try:
            return self.ipc_client.send_job(
                "apply_stage_midi",
                params,
                turn_id=turn_id,
                description=description or f"Stage MIDI '{clean_name}'",
                expected_project_path=expected_project_path,
                timeout_sec=timeout_sec,
            )
        except IpcError as exc:
            logger.warning("apply_stage_midi IPC failure: %s", exc)
            return _map_ipc_error(exc)

    def _prune_old_renders(self, renders_dir: Path) -> None:
        try:
            wavs = sorted(
                renders_dir.glob("*.wav"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in wavs[_MAX_KEPT_RENDERS:]:
                old.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Render pruning skipped: %s", exc)

    def analyze_audio(
        self,
        *,
        wav_path: str | None = None,
        reference_wav_path: str | None = None,
        compare_to_render_id: str | None = None,
        render_mode: str = "master",
        track_guid: str | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        max_duration_sec: float = 30.0,
        sample_rate: int = 48000,
        render_id: str | None = None,
        keep_wav: bool = True,
        expected_project_path: str | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        # Lazy import so MCP stdio boot stays fast when DSP isn't called yet.
        from bridge.analyze_audio import analyze_ab_wavs, analyze_wav

        renders_dir = self.ipc_client.root_dir / "renders"

        # Resolve optional reference WAV by render_id before rendering/analyzing.
        ref_from_id: Path | None = None
        clean_ref_id: str | None = None
        if compare_to_render_id:
            try:
                clean_ref_id = _sanitize_render_id(compare_to_render_id)
            except ValueError as exc:
                return _error_response("INVALID_PARAMS", str(exc))
            ref_from_id = renders_dir / f"{clean_ref_id}.wav"
            if not ref_from_id.is_file():
                return _error_response(
                    "RENDER_ID_NOT_FOUND",
                    f"No cached render found for render_id '{clean_ref_id}' ({ref_from_id}).",
                )

        # Offline WAV mode (does not require REAPER to be running).
        if wav_path:
            target_path = Path(wav_path)
            if not target_path.is_file():
                return _error_response(
                    "AUDIO_FILE_NOT_FOUND",
                    f"Audio file not found: {target_path}",
                )
            try:
                if reference_wav_path:
                    ref_path = Path(reference_wav_path)
                    if not ref_path.is_file():
                        return _error_response(
                            "AUDIO_FILE_NOT_FOUND",
                            f"Reference audio file not found: {ref_path}",
                        )
                    res = analyze_ab_wavs(
                        ref_path, target_path, a_label="reference", b_label="target"
                    )
                    res["ok"] = True
                    return res
                if ref_from_id is not None and clean_ref_id is not None:
                    res = analyze_ab_wavs(
                        ref_from_id,
                        target_path,
                        a_label=clean_ref_id,
                        b_label=target_path.name,
                    )
                    res["ok"] = True
                    return res
                return {
                    "ok": True,
                    "mode": "single",
                    "metrics": analyze_wav(target_path),
                }
            except (FileNotFoundError, ValueError, RuntimeError, OSError) as exc:
                return _error_response("AUDIO_ANALYSIS_ERROR", str(exc))

        # Live REAPER render mode (Action 42230, non-destructive).
        if render_mode not in _VALID_RENDER_MODES:
            return _error_response(
                "INVALID_PARAMS",
                f"Unsupported render_mode '{render_mode}'. "
                f"Expected one of: {sorted(_VALID_RENDER_MODES)}.",
            )
        if render_mode != "master" and not track_guid:
            return _error_response(
                "INVALID_PARAMS",
                f"'track_guid' is required for render_mode '{render_mode}'.",
            )
        if max_duration_sec <= 0:
            return _error_response(
                "INVALID_PARAMS",
                f"'max_duration_sec' must be > 0, got {max_duration_sec}.",
            )

        ipc_params: dict[str, Any] = {
            "render_mode": render_mode,
            "max_duration_sec": float(max_duration_sec),
            "sample_rate": int(sample_rate),
        }
        if track_guid:
            ipc_params["track_guid"] = str(track_guid)
        if start_sec is not None:
            ipc_params["start_sec"] = float(start_sec)
        if end_sec is not None:
            ipc_params["end_sec"] = float(end_sec)
        if render_id:
            try:
                ipc_params["render_id"] = _sanitize_render_id(render_id)
            except ValueError as exc:
                return _error_response("INVALID_PARAMS", str(exc))

        try:
            render_resp = self.ipc_client.send_job(
                "render_audio",
                ipc_params,
                expected_project_path=expected_project_path,
                timeout_sec=45.0 if timeout_sec is None else float(timeout_sec),
            )
        except IpcError as exc:
            logger.warning("analyze_audio render IPC failure: %s", exc)
            return _map_ipc_error(exc)

        if not render_resp.get("ok"):
            return render_resp

        rinfo = render_resp["result"]
        created_files: list[Path] = []
        try:
            if render_mode == "track_ab":
                pre_path = Path(rinfo["pre_wav_path"])
                post_path = Path(rinfo["post_wav_path"])
                created_files.extend([pre_path, post_path])
                res = analyze_ab_wavs(
                    pre_path, post_path, a_label="pre_fx", b_label="post_fx"
                )
                res["ok"] = True
                res["pre_render_id"] = rinfo.get("pre_render_id")
                res["post_render_id"] = rinfo.get("post_render_id")
                res["render_info"] = rinfo
                return res

            out_path = Path(rinfo["wav_path"])
            created_files.append(out_path)
            new_render_id = rinfo.get("render_id")

            if ref_from_id is not None and clean_ref_id is not None:
                res = analyze_ab_wavs(
                    ref_from_id,
                    out_path,
                    a_label=clean_ref_id,
                    b_label=str(new_render_id or out_path.name),
                )
                res["ok"] = True
                res["render_id"] = new_render_id
                res["reference_render_id"] = clean_ref_id
                res["render_info"] = rinfo
                return res

            return {
                "ok": True,
                "mode": "single",
                "render_id": new_render_id,
                "render_info": rinfo,
                "metrics": analyze_wav(out_path),
            }
        except (FileNotFoundError, ValueError, RuntimeError, OSError, KeyError) as exc:
            return _error_response("AUDIO_ANALYSIS_ERROR", str(exc))
        finally:
            if not keep_wav:
                for p in created_files:
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        pass
            elif created_files:
                self._prune_old_renders(renders_dir)

    def _resolve_ml_python(self) -> str:
        env_py = os.environ.get("REAPER_AGENT_ML_PYTHON")
        if env_py:
            return env_py
        # Prefer repo-local ml/.venv, fallback to sibling of REAPER_AGENT_ROOT
        for base in (self.ipc_client.root_dir, Path(__file__).resolve().parent.parent):
            cand = base / "ml" / ".venv" / "Scripts" / "python.exe"
            if cand.is_file():
                return str(cand)
        return sys.executable

    def _find_item_in_snapshot(
        self, snapshot_result: dict[str, Any], item_guid: str
    ) -> dict[str, Any] | None:
        ui = snapshot_result.get("ui_context") or {}
        for item in ui.get("selected_items") or []:
            if item.get("item_guid") == item_guid:
                return item
        for track in snapshot_result.get("tracks") or []:
            for item in track.get("items") or []:
                if item.get("item_guid") == item_guid:
                    return item
        return None

    def transcribe_stem(
        self,
        *,
        audio_path: str | None = None,
        item_guid: str | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        instrument_type: str = "poly_multi",
        drum_map: str = "ad2",
        groove_strength: float = 0.0,
        max_shift_ms: float = 25.0,
        reference_onsets_sec: list[float] | None = None,
        backend: str = "auto",
        model_variant: str = "auto",
        device: str = "auto",
        precision: str = "auto",
        batch_size: int | None = None,
        use_reaper_tempo_map: bool = True,
        bpm: float | None = None,
        output_mid_path: str | None = None,
        timeout_sec: float = 300.0,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> dict[str, Any]:
        if not audio_path and not item_guid:
            return _error_response(
                "INVALID_PARAMS",
                "Provide either 'audio_path' or 'item_guid'.",
            )
        if instrument_type not in ("piano", "monophonic_lead", "poly_multi", "drums"):
            return _error_response(
                "INVALID_PARAMS",
                f"Unsupported instrument_type '{instrument_type}'.",
            )
        if drum_map not in ("ad2", "gm"):
            return _error_response(
                "INVALID_PARAMS",
                f"Unsupported drum_map '{drum_map}' (expected 'ad2' or 'gm').",
            )
        if backend not in ("auto", "yourmt3", "piano_bytedance", "test_onset"):
            return _error_response(
                "INVALID_PARAMS",
                f"Unsupported backend '{backend}' (expected 'auto', 'yourmt3', 'piano_bytedance', or 'test_onset').",
            )

        snapshot_result: dict[str, Any] | None = None
        resolved_audio: str | None = audio_path
        slice_start = start_sec
        slice_end = end_sec
        stage_start_sec = 0.0

        if item_guid:
            snap_resp = self.get_state_snapshot(include_items=True)
            if not snap_resp.get("ok"):
                return snap_resp
            snapshot_result = snap_resp["result"]
            item = self._find_item_in_snapshot(snapshot_result, item_guid)
            if item is None:
                return _error_response(
                    "ITEM_NOT_FOUND",
                    f"Media item with GUID '{item_guid}' not found in active REAPER project.",
                )
            if item.get("is_midi"):
                return _error_response(
                    "INVALID_PARAMS",
                    f"Item '{item_guid}' is a MIDI item, not an audio stem.",
                )
            resolved_audio = str(item.get("source_path") or "")
            if not resolved_audio:
                return _error_response(
                    "AUDIO_FILE_NOT_FOUND",
                    f"Item '{item_guid}' has no source audio file path.",
                )
            offset = float(item.get("start_offset_sec") or 0.0)
            length = float(item.get("length_sec") or 0.0)
            stage_start_sec = float(item.get("start_sec") or 0.0)
            if slice_start is None:
                slice_start = offset
            if slice_end is None and length > 0.0:
                slice_end = offset + length

        assert resolved_audio is not None
        if not Path(resolved_audio).is_file():
            return _error_response(
                "AUDIO_FILE_NOT_FOUND",
                f"Audio file not found: {resolved_audio}",
            )

        # Pull REAPER tempo map if requested and worker is alive.
        eff_bpm = float(bpm) if bpm is not None else 120.0
        eff_ts_num = 4
        eff_ts_den = 4
        tempo_markers: list[dict[str, Any]] | None = None
        if use_reaper_tempo_map:
            if snapshot_result is None:
                try:
                    snap_resp = self.ipc_client.send_job(
                        "get_state_snapshot",
                        {"include_items": False},
                        timeout_sec=5.0,
                    )
                    if snap_resp.get("ok"):
                        snapshot_result = snap_resp["result"]
                except IpcError:
                    snapshot_result = None
            if snapshot_result is not None:
                proj = snapshot_result.get("project") or {}
                if bpm is None and proj.get("bpm"):
                    eff_bpm = float(proj["bpm"])
                eff_ts_num = int(proj.get("timesig_num") or 4)
                eff_ts_den = int(proj.get("timesig_denom") or 4)
                markers = proj.get("tempo_markers")
                if isinstance(markers, list) and markers:
                    tempo_markers = markers

        repo_root = Path(__file__).resolve().parent.parent
        worker_script = repo_root / "ml" / "transcribe_stem.py"
        if not worker_script.is_file():
            return _error_response(
                "TRANSCRIPTION_ERROR",
                f"Missing ML worker script: {worker_script}",
            )

        cmd = [
            self._resolve_ml_python(),
            str(worker_script),
            "--audio",
            str(resolved_audio),
            "--instrument-type",
            instrument_type,
            "--drum-map",
            drum_map,
            "--backend",
            backend,
            "--model-variant",
            model_variant,
            "--device",
            device,
            "--precision",
            precision,
            "--bpm",
            str(eff_bpm),
            "--timesig-num",
            str(eff_ts_num),
            "--timesig-denom",
            str(eff_ts_den),
            "--groove-strength",
            str(float(groove_strength)),
            "--max-shift-ms",
            str(float(max_shift_ms)),
            "--clip-start-sec",
            str(stage_start_sec),
        ]
        if slice_start is not None:
            cmd.extend(["--start-sec", str(float(slice_start))])
        if slice_end is not None:
            cmd.extend(["--end-sec", str(float(slice_end))])
        if batch_size is not None:
            cmd.extend(["--batch-size", str(int(batch_size))])
        if tempo_markers:
            cmd.extend(["--tempo-map-json", json.dumps(tempo_markers)])
        if reference_onsets_sec:
            cmd.extend(["--reference-onsets-json", json.dumps(list(reference_onsets_sec))])
        if output_mid_path:
            cmd.extend(["--output-mid", str(output_mid_path)])

        logger.info("Launching ML worker: %s", " ".join(cmd[:6]))
        stdout_chunks: list[str] = []
        stderr_lines: list[str] = []

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(repo_root),
            )
        except OSError as exc:
            return _error_response("TRANSCRIPTION_ERROR", f"Failed to launch ML worker: {exc}")

        def _read_stdout() -> None:
            assert proc.stdout is not None
            stdout_chunks.append(proc.stdout.read())

        stdout_thread = threading.Thread(target=_read_stdout, daemon=True)
        stdout_thread.start()

        deadline = time.monotonic() + max(1.0, float(timeout_sec))
        timed_out = False
        try:
            assert proc.stderr is not None
            for line in proc.stderr:
                stripped = line.strip()
                if stripped.startswith("PROGRESS "):
                    parts = stripped.split(" ", 2)
                    if len(parts) >= 2 and on_progress is not None:
                        try:
                            prog = float(parts[1])
                            msg = parts[2] if len(parts) >= 3 else ""
                            on_progress(prog, msg)
                        except ValueError:
                            pass
                elif stripped:
                    stderr_lines.append(stripped)
                if time.monotonic() > deadline:
                    timed_out = True
                    proc.kill()
                    break

            remaining = max(0.5, deadline - time.monotonic())
            if not timed_out:
                try:
                    proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    proc.kill()
                    proc.wait(timeout=5.0)
            else:
                proc.wait(timeout=5.0)
        finally:
            stdout_thread.join(timeout=5.0)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()

        if timed_out:
            return _error_response(
                "TRANSCRIPTION_TIMEOUT",
                f"Transcription exceeded timeout ({timeout_sec:.0f}s). "
                "Try slicing a shorter Time Selection.",
            )

        stdout_text = "".join(stdout_chunks).strip()
        if not stdout_text:
            tail = " | ".join(stderr_lines[-5:]) if stderr_lines else "no output"
            return _error_response(
                "TRANSCRIPTION_ERROR",
                f"ML worker exited with code {proc.returncode} and empty stdout ({tail}).",
            )

        try:
            payload = json.loads(stdout_text)
        except json.JSONDecodeError as exc:
            tail = " | ".join(stderr_lines[-5:]) if stderr_lines else ""
            return _error_response(
                "TRANSCRIPTION_ERROR",
                f"ML worker returned invalid JSON ({exc}). stderr={tail}",
            )

        if not isinstance(payload, dict):
            return _error_response(
                "TRANSCRIPTION_ERROR",
                "ML worker returned non-object JSON payload.",
            )

        if payload.get("ok"):
            payload["recommended_stage_args"] = {
                "stage_name": Path(resolved_audio).stem,
                "start_sec": round(stage_start_sec, 6),
                "midi_path": payload.get("midi_path"),
            }
        return payload
