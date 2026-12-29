"""Standalone CLI worker for Stem-to-MIDI transcription (Phase 4a).

STDIO CONTRACT:
- All logs and progress lines (`PROGRESS <0..1> <message>`) go to stderr.
- ONLY the final structured JSON result goes to stdout.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

import soundfile as sf

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from bridge.midi_parser import write_simple_midi_file  # noqa: E402
from ml.device_utils import detect_hardware_profile  # noqa: E402
from ml.postprocess import TempoGrid, postprocess_transcription  # noqa: E402
from ml.piano_backend import (  # noqa: E402
    check_piano_bytedance_ready,
    transcribe_with_piano_bytedance,
)
from ml.yourmt3_backend import (  # noqa: E402
    ModelNotInstalledError,
    transcribe_test_onset,
    transcribe_with_yourmt3,
)


def _emit_progress(progress: float, message: str) -> None:
    clamped = max(0.0, min(1.0, float(progress)))
    print(f"PROGRESS {clamped:.3f} {message}", file=sys.stderr, flush=True)


def _emit_json(payload: dict[str, Any], exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    raise SystemExit(exit_code)


def _slice_audio_to_wav(
    src_path: Path,
    dst_path: Path,
    start_sec: float | None,
    end_sec: float | None,
) -> tuple[float, float, int]:
    """Slice [start_sec, end_sec] to a temp WAV to cut VRAM/time on GTX 1060."""
    info = sf.info(str(src_path))
    sr = int(info.samplerate)
    total_frames = int(info.frames)
    total_dur = total_frames / float(sr) if sr > 0 else 0.0

    s_sec = max(0.0, float(start_sec)) if start_sec is not None else 0.0
    e_sec = min(total_dur, float(end_sec)) if end_sec is not None else total_dur
    if e_sec <= s_sec:
        raise ValueError(
            f"Invalid slice bounds [{s_sec:.3f}, {e_sec:.3f}] for audio duration {total_dur:.3f}s"
        )

    start_frame = int(round(s_sec * sr))
    stop_frame = min(total_frames, int(round(e_sec * sr)))
    data, read_sr = sf.read(
        str(src_path),
        start=start_frame,
        stop=stop_frame,
        dtype="float32",
        always_2d=True,
    )
    sf.write(str(dst_path), data, read_sr, subtype="FLOAT")
    return s_sec, (stop_frame - start_frame) / float(read_sr), int(read_sr)


def main() -> None:
    parser = argparse.ArgumentParser(description="Transcribe audio stem to MIDI.")
    parser.add_argument("--audio", required=True, help="Path to source WAV/FLAC file.")
    parser.add_argument("--start-sec", type=float, default=None)
    parser.add_argument("--end-sec", type=float, default=None)
    parser.add_argument(
        "--instrument-type",
        choices=("piano", "monophonic_lead", "poly_multi", "drums"),
        default="poly_multi",
    )
    parser.add_argument("--drum-map", choices=("ad2", "gm"), default="ad2")
    parser.add_argument(
        "--backend",
        choices=("auto", "yourmt3", "piano_bytedance", "test_onset"),
        default="auto",
    )
    parser.add_argument(
        "--model-variant",
        choices=("auto", "ymt3_plus", "yptf_multi", "yptf_moe", "yptf_moe_ps"),
        default="auto",
    )
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument(
        "--precision", choices=("auto", "fp32", "fp16", "bf16"), default="auto"
    )
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--bpm", type=float, default=120.0)
    parser.add_argument("--timesig-num", type=int, default=4)
    parser.add_argument("--timesig-denom", type=int, default=4)
    parser.add_argument("--tempo-map-json", default=None)
    parser.add_argument("--groove-strength", type=float, default=0.0)
    parser.add_argument("--max-shift-ms", type=float, default=25.0)
    parser.add_argument("--reference-onsets-json", default=None)
    parser.add_argument("--clip-start-sec", type=float, default=0.0)
    parser.add_argument("--min-duration-sec", type=float, default=0.03)
    parser.add_argument("--min-velocity", type=int, default=12)
    parser.add_argument("--output-mid", default=None)
    args = parser.parse_args()

    audio_path = Path(args.audio)
    if not audio_path.is_file():
        _emit_json(
            {
                "ok": False,
                "error_code": "AUDIO_FILE_NOT_FOUND",
                "error": f"Audio file not found: {audio_path}",
            },
            exit_code=1,
        )

    tempo_markers = None
    if args.tempo_map_json:
        try:
            tempo_markers = json.loads(args.tempo_map_json)
        except json.JSONDecodeError as exc:
            _emit_json(
                {
                    "ok": False,
                    "error_code": "INVALID_PARAMS",
                    "error": f"Invalid --tempo-map-json: {exc}",
                },
                exit_code=1,
            )

    ref_onsets = None
    if args.reference_onsets_json:
        try:
            ref_onsets = json.loads(args.reference_onsets_json)
        except json.JSONDecodeError as exc:
            _emit_json(
                {
                    "ok": False,
                    "error_code": "INVALID_PARAMS",
                    "error": f"Invalid --reference-onsets-json: {exc}",
                },
                exit_code=1,
            )

    _emit_progress(0.05, "Detecting hardware profile...")
    hw_profile = detect_hardware_profile(
        requested_device=args.device,
        requested_precision=args.precision,
        requested_batch_size=args.batch_size,
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        slice_path = Path(tmpdir) / "slice.wav"
        try:
            _emit_progress(0.10, "Slicing input audio...")
            actual_start, slice_dur, _sr = _slice_audio_to_wav(
                audio_path, slice_path, args.start_sec, args.end_sec
            )
        except (OSError, ValueError, RuntimeError) as exc:
            _emit_json(
                {
                    "ok": False,
                    "error_code": "AUDIO_SLICE_ERROR",
                    "error": str(exc),
                },
                exit_code=1,
            )

        chosen_backend = args.backend
        if chosen_backend == "auto":
            if (
                args.instrument_type == "piano"
                and check_piano_bytedance_ready(ROOT_DIR)["ready"]
            ):
                chosen_backend = "piano_bytedance"
            else:
                chosen_backend = "yourmt3"

        try:
            if chosen_backend == "piano_bytedance":
                raw_out = transcribe_with_piano_bytedance(
                    slice_path,
                    root_dir=ROOT_DIR,
                    hardware_profile=hw_profile,
                    progress_cb=_emit_progress,
                )
            elif chosen_backend == "yourmt3":
                raw_out = transcribe_with_yourmt3(
                    slice_path,
                    root_dir=ROOT_DIR,
                    instrument_type=args.instrument_type,
                    model_variant=args.model_variant,
                    hardware_profile=hw_profile,
                    progress_cb=_emit_progress,
                )
            else:
                raw_out = transcribe_test_onset(
                    slice_path,
                    instrument_type=args.instrument_type,
                    progress_cb=_emit_progress,
                )
        except ModelNotInstalledError as exc:
            _emit_json(
                {
                    "ok": False,
                    "error_code": "MODEL_NOT_INSTALLED",
                    "error": str(exc),
                    "hardware_profile": hw_profile,
                },
                exit_code=1,
            )
        except Exception as exc:  # noqa: BLE001
            _emit_json(
                {
                    "ok": False,
                    "error_code": "TRANSCRIPTION_ERROR",
                    "error": str(exc),
                    "hardware_profile": hw_profile,
                },
                exit_code=1,
            )

    _emit_progress(0.90, "Running deterministic cleanup & groove-lock...")
    tempo_grid = TempoGrid(
        bpm=args.bpm,
        timesig_num=args.timesig_num,
        timesig_denom=args.timesig_denom,
        tempo_markers=tempo_markers,
    )
    processed = postprocess_transcription(
        raw_out["notes"],
        raw_out.get("ccs", []),
        raw_out.get("pitch_bends", []),
        instrument_type=args.instrument_type,
        drum_map=args.drum_map,
        tempo_grid=tempo_grid,
        groove_strength=args.groove_strength,
        max_shift_ms=args.max_shift_ms,
        reference_onsets_sec=ref_onsets,
        clip_start_sec=args.clip_start_sec + actual_start,
        min_duration_sec=args.min_duration_sec,
        min_velocity=args.min_velocity,
    )

    if args.output_mid:
        out_mid = Path(args.output_mid)
    else:
        out_dir = ROOT_DIR / "renders"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_mid = out_dir / f"stem_{args.instrument_type}_{uuid.uuid4().hex[:8]}.mid"

    write_simple_midi_file(
        out_mid,
        notes=processed["notes"],
        ccs=processed["ccs"],
        pitch_bends=processed["pitch_bends"],
        bpm=args.bpm,
    )
    _emit_progress(1.0, "Done.")

    _emit_json(
        {
            "ok": True,
            "backend": chosen_backend,
            "model_variant": raw_out.get("model_variant"),
            "device_used": raw_out.get("device_used"),
            "precision_used": raw_out.get("precision_used"),
            "instrument_type": args.instrument_type,
            "drum_map": args.drum_map if args.instrument_type == "drums" else None,
            "source_audio_path": str(audio_path),
            "slice_start_sec": round(actual_start, 6),
            "duration_sec": round(slice_dur, 6),
            "midi_path": str(out_mid),
            "notes": processed["notes"],
            "ccs": processed["ccs"],
            "pitch_bends": processed["pitch_bends"],
            "summary": processed["summary"],
            "hardware_profile": hw_profile,
        },
        exit_code=0,
    )


if __name__ == "__main__":
    main()
