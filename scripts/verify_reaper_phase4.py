"""Live Phase 4a helper: check ML readiness, optionally transcribe & stage to REAPER."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from bridge.ipc_client import ReaperIpcClient  # noqa: E402
from bridge.service import ReaperBridgeService  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify Phase 4a ML readiness and optionally transcribe + stage."
    )
    parser.add_argument("--audio", default=None, help="Source WAV/FLAC path.")
    parser.add_argument("--item-guid", default=None, help="REAPER audio item GUID.")
    parser.add_argument(
        "--instrument-type",
        choices=("piano", "monophonic_lead", "poly_multi", "drums"),
        default="piano",
    )
    parser.add_argument("--drum-map", choices=("ad2", "gm"), default="ad2")
    parser.add_argument(
        "--backend", choices=("yourmt3", "test_onset"), default="yourmt3"
    )
    parser.add_argument("--groove-strength", type=float, default=0.0)
    parser.add_argument("--max-shift-ms", type=float, default=25.0)
    parser.add_argument("--stage", action="store_true", help="Stage output MIDI in REAPER.")
    parser.add_argument("--route-to-track-guid", default=None)
    args = parser.parse_args()

    ml_py = ROOT_DIR / "ml" / ".venv" / "Scripts" / "python.exe"
    setup_py = ROOT_DIR / "ml" / "setup_models.py"
    py_exe = str(ml_py) if ml_py.is_file() else sys.executable

    print("1) Checking ML hardware & YourMT3+ readiness...")
    chk = subprocess.run(
        [py_exe, str(setup_py), "--check-only"],
        capture_output=True,
        text=True,
        check=False,
    )
    print(chk.stdout or chk.stderr)

    if not args.audio and not args.item_guid:
        print("Pass --audio <path> or --item-guid <guid> to run a transcription.")
        return

    service = ReaperBridgeService(ReaperIpcClient(ROOT_DIR))
    print(f"2) Running transcribe_stem (backend={args.backend})...")
    res = service.transcribe_stem(
        audio_path=args.audio,
        item_guid=args.item_guid,
        instrument_type=args.instrument_type,
        drum_map=args.drum_map,
        backend=args.backend,
        groove_strength=args.groove_strength,
        max_shift_ms=args.max_shift_ms,
        on_progress=lambda p, m: print(f"   [{p*100:5.1f}%] {m}"),
    )
    if not res.get("ok"):
        print(json.dumps(res, indent=2, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)

    print(
        f"   [OK] Wrote {len(res['notes'])} note(s) to {res['midi_path']} "
        f"(device={res.get('device_used')}, precision={res.get('precision_used')})"
    )

    if args.stage:
        sargs = res["recommended_stage_args"]
        print(f"3) Staging MIDI onto '[STAGE] {sargs['stage_name']}'...")
        stage_res = service.apply_stage_midi(
            sargs["stage_name"],
            start_sec=sargs["start_sec"],
            midi_path=sargs["midi_path"],
            route_to_track_guid=args.route_to_track_guid,
            turn_id="phase4-verify",
        )
        print(json.dumps(stage_res, indent=2, ensure_ascii=False))
        if not stage_res.get("ok"):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
