"""Local stdio MCP server exposing REAPER bridge primitives (Phase 2).

STRICT STDIO RULE: Never write logs, warnings, or prints to stdout.
All diagnostics go to logs/bridge.log and stderr only.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

# Support running both as `python -m bridge.server` and `python bridge/server.py`.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import Context, MCPServer  # noqa: E402

from bridge.ipc_client import ReaperIpcClient  # noqa: E402
from bridge.service import ReaperBridgeService  # noqa: E402


def _resolve_root_dir() -> Path:
    env_root = os.environ.get("REAPER_AGENT_ROOT")
    if env_root:
        return Path(env_root).resolve()
    return Path(__file__).resolve().parent.parent


def _configure_logging(root_dir: Path) -> None:
    logs_dir = root_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "bridge.log"

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    )

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()
    root_logger.addHandler(file_handler)
    root_logger.addHandler(stderr_handler)


ROOT_DIR = _resolve_root_dir()
_configure_logging(ROOT_DIR)
logger = logging.getLogger("bridge.server")

_ipc_client = ReaperIpcClient(ROOT_DIR)
_service = ReaperBridgeService(_ipc_client)

mcp = MCPServer("reaper-agent")


@mcp.tool()
def get_state_snapshot(
    include_fx_params: bool | None = None,
    track_guids: list[str] | None = None,
    fx_guids: list[str] | None = None,
    param_query: str | None = None,
    include_items: bool = True,
    include_empty_params: bool = False,
    max_items_per_track: int = 50,
    max_params_per_fx: int = 128,
) -> dict[str, Any]:
    """Read REAPER project state in two stages to avoid Kontakt/AD2 token blowup.

    Default mode returns a lean project skeleton (BPM, tempo markers, tracks,
    sends, FX names/GUIDs/enabled/wet, item summaries) plus REAPER UI context
    (selected tracks, selected items with source WAV path, time selection,
    edit cursor) and a scoped state_hash unaffected by cursor/selection clicks.

    To inspect FX parameter values, pass track_guids, fx_guids, and/or a
    case-insensitive '|' OR-separated param_query (e.g. "freq|gain|thresh").
    Returns both normalized (0.0-1.0) and formatted display_value strings while
    filtering empty '#000' dummy slots by default.
    """
    return _service.get_state_snapshot(
        include_fx_params=include_fx_params,
        track_guids=track_guids,
        fx_guids=fx_guids,
        param_query=param_query,
        include_items=include_items,
        include_empty_params=include_empty_params,
        max_items_per_track=max_items_per_track,
        max_params_per_fx=max_params_per_fx,
    )


@mcp.tool()
def get_track_midi(
    track_guid: str,
    start_sec: float | None = None,
    end_sec: float | None = None,
    max_notes: int = 400,
    include_ccs: bool = False,
    include_muted: bool = False,
) -> dict[str, Any]:
    """Read MIDI notes (and optional CCs) from a single track within a time window.

    Use this on-demand whenever you need to inspect an existing melody, chord
    progression, or drum pattern on a track without bloating get_state_snapshot
    or reading raw .rpp files. Pass `start_sec` and `end_sec` (e.g. from the
    user's time selection) to keep the result small and focused.

    Returns sorted notes (`start_sec`, `end_sec`, `duration_sec`, `pitch`,
    `note_name`, `velocity`, `channel`) plus a compact `summary` with
    `unique_pitches`, pitch counts, and time span.
    """
    return _service.get_track_midi(
        track_guid,
        start_sec=start_sec,
        end_sec=end_sec,
        max_notes=max_notes,
        include_ccs=include_ccs,
        include_muted=include_muted,
    )


@mcp.tool()
def apply_param_patch(
    patches: list[dict[str, Any]],
    expected_state_hash: str | None = None,
    hash_scope: dict[str, Any] | None = None,
    epsilon: float = 1e-4,
    turn_id: str | None = None,
    description: str | None = None,
    expected_project_path: str | None = None,
) -> dict[str, Any]:
    """Apply an atomic, GUID-addressed parameter patch inside one REAPER Undo block.

    Every patch validates its `before` / `before_norm` value against live REAPER
    state before any mutation is written (all-or-nothing preflight + Undo rollback
    on error). COMPLETE list of supported patch types (do NOT probe unknown types):
    - fx_param: {"type": "fx_param", "track_guid": "...", "fx_guid": "...", "param_index": 0, "before_norm": 0.5, "after_norm": 0.7}
    - fx_meta: {"type": "fx_meta", "track_guid": "...", "fx_guid": "...", "field": "enabled"|"wet", "before": true|0.5, "after": false|0.3}
    - fx_add: {"type": "fx_add", "track_guid": "...", "fx_name": "ReaEQ", "position": 0, "skip_if_exists": false}
    - track_param: {"type": "track_param", "track_guid": "...", "field": "volume"|"volume_db"|"pan"|"mute"|"solo"|"name", "before": ..., "after": ...}
    - track_delete: {"type": "track_delete", "track_guid": "...", "before_name": "Spur 7"} (undoable via REAPER Undo)
    - send_param: {"type": "send_param", "track_guid": "...", "send_index": 0, "field": "volume"|"volume_db"|"mute", "before": ..., "after": ...}
      (may pass "dest_track_guid" instead of "send_index")
    - envelope_points: {"type": "envelope_points", "track_guid": "...", "target": "track_volume"|"track_pan"|"fx_param", "fx_guid"?: "...", "param_index"?: 0, "clear_range"?: true, "points": [{"time_sec": 8.0, "value_db": -6.0, "shape"?: 0, "tension"?: 0.0}]}
      Note: for "track_volume", REAPER moves the track fader to 0 dB when creating a new Volume envelope, so `value_db` points represent the ABSOLUTE track volume in dB (anchor them around the track's prior `volume_db`!). For "fx_param", use `value_norm` (0..1); for "track_pan", use `value` (-1..+1).

    Returns readback actual values and formatted display strings for every change.
    """
    return _service.apply_param_patch(
        patches,
        expected_state_hash=expected_state_hash,
        hash_scope=hash_scope,
        epsilon=epsilon,
        turn_id=turn_id,
        description=description,
        expected_project_path=expected_project_path,
    )


@mcp.tool()
def apply_stage_midi(
    stage_name: str,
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
) -> dict[str, Any]:
    """Stage MIDI non-destructively onto a [STAGE] <Name> track with zero popups.

    Accepts a Standard MIDI File path (`midi_path`, Format 0/1) and/or direct
    event lists (`notes`, `ccs`, `pitch_bends`), where event timestamps are
    relative to `start_sec`. Event object schemas:
    - notes: {"pitch": 60, "start_sec": 0.0, "end_sec": 0.5, "velocity": 90, "channel": 0}
      (also accepts `duration_sec` or `start`/`duration` instead of `end_sec`)
    - ccs: {"time_sec": 0.0, "cc": 64, "value": 127, "channel": 0}
    - pitch_bends: {"time_sec": 0.0, "value": 8192, "channel": 0}

    Writes events directly via MIDI_SetAllEvts aligned to REAPER's tempo map.
    When `route_to_track_guid` is provided, automatically creates a MIDI-only
    Send (I_SRCCHAN=-1, I_MIDIFLAGS=0) to the target instrument track (e.g.
    Kontakt 8 or Addictive Drums 2) so staged MIDI is audible immediately.
    """
    return _service.apply_stage_midi(
        stage_name,
        start_sec=start_sec,
        duration_sec=duration_sec,
        midi_path=midi_path,
        notes=notes,
        ccs=ccs,
        pitch_bends=pitch_bends,
        route_to_track_guid=route_to_track_guid,
        replace_existing=replace_existing,
        turn_id=turn_id,
        description=description,
        expected_project_path=expected_project_path,
    )


@mcp.tool()
def analyze_audio(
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
) -> dict[str, Any]:
    """Analyze audio metrics or compute a loudness-matched A/B diff.

    Two modes:
    1. Offline WAV mode (`wav_path` set): analyzes an existing WAV/FLAC file
       directly (plus optional `reference_wav_path` or `compare_to_render_id` diff).
    2. Live REAPER render mode (`wav_path` omitted): triggers a non-destructive
       render via Action 42230 (restoring all RENDER_* settings, selection, and
       FX bypass states) over the active Time Selection or explicit
       `start_sec`/`end_sec` (capped at `max_duration_sec`).
       Supported `render_mode`: "master", "track_post_fx", "track_pre_fx", "track_ab"
       (renders pre_fx vs post_fx back-to-back and returns the B-A diff).

    Metrics include ITU-R BS.1770-4 integrated LUFS, 4x oversampled True Peak
    (dBTP), clipping overs, loudness-matched spectral bands (sub/low_mid/mid/
    presence/sibilance/air), crest factor, EBU Tech 3342 short-term LRA,
    pause noise floor, transient tail-to-body ratio, M/S balance, phase
    correlation (-1..+1), and explicit validity flags (null when unreliable).
    """
    return _service.analyze_audio(
        wav_path=wav_path,
        reference_wav_path=reference_wav_path,
        compare_to_render_id=compare_to_render_id,
        render_mode=render_mode,
        track_guid=track_guid,
        start_sec=start_sec,
        end_sec=end_sec,
        max_duration_sec=max_duration_sec,
        sample_rate=sample_rate,
        render_id=render_id,
        keep_wav=keep_wav,
        expected_project_path=expected_project_path,
    )


@mcp.tool()
async def transcribe_stem(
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
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Transcribe an audio stem or selected REAPER item to cleaned MIDI.

    Backends (`backend="auto"`):
    - `piano_bytedance` (automatically used for `instrument_type="piano"` when
      installed): ByteDance High-Resolution Piano Transcription with continuous
      per-note velocity (1-127) and sustain pedal (CC64).
    - `yourmt3` (default for `poly_multi`, `drums`, `monophonic_lead`, or piano
      fallback): YourMT3+ (`yptf_moe`, `yptf_moe_ps`, `yptf_multi`, `ymt3_plus`).
      6 GB+ GPUs (GTX 1060 6GB, RTX 4070 Super) default to `yptf_moe`.

    Runs in the isolated `ml/.venv` subprocess with live MCP progress
    notifications. Pass either `audio_path` or a REAPER `item_guid` (reads
    source WAV, bounds, and REAPER's tempo map automatically). Post-processing
    runs deterministic ghost-note cleanup, overlap trimming, CC thinning,
    optional clamped Groove-Lock (`groove_strength` 0..1, `max_shift_ms`), and
    AD2/GM drum mapping when `instrument_type="drums"`. Returns `midi_path`,
    events, and `recommended_stage_args` ready for `apply_stage_midi`.
    """
    loop = asyncio.get_running_loop()

    def _forward_progress(progress: float, message: str) -> None:
        if ctx is None:
            return
        asyncio.run_coroutine_threadsafe(
            ctx.report_progress(progress, 1.0, message),
            loop,
        )

    return await asyncio.to_thread(
        _service.transcribe_stem,
        audio_path=audio_path,
        item_guid=item_guid,
        start_sec=start_sec,
        end_sec=end_sec,
        instrument_type=instrument_type,
        drum_map=drum_map,
        groove_strength=groove_strength,
        max_shift_ms=max_shift_ms,
        reference_onsets_sec=reference_onsets_sec,
        backend=backend,
        model_variant=model_variant,
        device=device,
        precision=precision,
        batch_size=batch_size,
        use_reaper_tempo_map=use_reaper_tempo_map,
        bpm=bpm,
        output_mid_path=output_mid_path,
        on_progress=_forward_progress if ctx is not None else None,
    )


def main() -> None:
    logger.info("Starting reaper-agent MCP stdio server (root=%s)", ROOT_DIR)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
