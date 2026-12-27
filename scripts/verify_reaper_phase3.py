"""Live Phase 3 verification: non-destructive REAPER render + audio analysis."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from bridge.ipc_client import ReaperIpcClient  # noqa: E402
from bridge.service import ReaperBridgeService  # noqa: E402


def fail(message: str) -> None:
    print(f"[FAIL] {message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run live Phase 3 non-destructive render & audio analysis check."
    )
    parser.add_argument(
        "--mode",
        choices=("master", "track_post_fx", "track_pre_fx", "track_ab"),
        default="master",
    )
    parser.add_argument("--track-guid", default=None)
    parser.add_argument("--start", type=float, default=None)
    parser.add_argument("--end", type=float, default=None)
    parser.add_argument("--compare-to", default=None)
    parser.add_argument("--keep-wav", action="store_true")
    args = parser.parse_args()

    client = ReaperIpcClient(ROOT_DIR)
    service = ReaperBridgeService(client)

    print(f"1) Running analyze_audio (mode={args.mode})...")
    res = service.analyze_audio(
        render_mode=args.mode,
        track_guid=args.track_guid,
        start_sec=args.start,
        end_sec=args.end,
        compare_to_render_id=args.compare_to,
        keep_wav=args.keep_wav,
    )
    if not res.get("ok"):
        fail(f"analyze_audio failed: {res}")

    print("   [OK] Render & analysis succeeded!")
    print(json.dumps(res, indent=2, ensure_ascii=False))
    print(
        "\nVerify in REAPER: Render settings, track selection, and FX bypass states "
        "should be completely unchanged."
    )


if __name__ == "__main__":
    main()
