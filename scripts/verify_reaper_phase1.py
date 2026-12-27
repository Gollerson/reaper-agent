"""Live Phase 1 verification against a running REAPER instance with agent_worker.lua."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from bridge.ipc_client import IpcError, ReaperIpcClient  # noqa: E402

UTF8_TRACK_NAME = "ÄÖÜ Test-Spur ß"
TEST_TURN_ID = "phase1-verify"


def fail(message: str) -> None:
    print(f"[FAIL] {message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> None:
    client = ReaperIpcClient(ROOT_DIR)

    print("1) Checking heartbeat...")
    try:
        hb = client.check_heartbeat()
    except IpcError as exc:
        fail(str(exc))
    print(
        f"   [OK] Worker running | REAPER {hb.get('reaper_version')} | "
        f"project={hb.get('active_project_path') or '<unsaved>'}"
    )

    print("2) Sending ping...")
    ping_res = client.send_job("ping")
    if not ping_res.get("ok"):
        fail(f"ping failed: {ping_res}")
    initial_tracks = int(ping_res["result"]["track_count"])
    print(
        f"   [OK] REAPER {ping_res['result']['reaper_version']} | "
        f"tracks={initial_tracks} | dirty={ping_res['result']['is_dirty']} | "
        f"undo_top={ping_res['result'].get('undo_top')!r}"
    )

    print(f"3) Creating UTF-8 test track '{UTF8_TRACK_NAME}' (turn_id={TEST_TURN_ID})...")
    create_res = client.send_job(
        "test_create_track",
        {"name": UTF8_TRACK_NAME},
        turn_id=TEST_TURN_ID,
        description="Create UTF-8 test track",
    )
    if not create_res.get("ok"):
        fail(f"test_create_track failed: {create_res}")
    created_name = create_res["result"].get("name")
    if created_name != UTF8_TRACK_NAME:
        fail(f"UTF-8 name mismatch: expected {UTF8_TRACK_NAME!r}, got {created_name!r}")

    after_create = client.send_job("ping")
    tracks_after_create = int(after_create["result"]["track_count"])
    if tracks_after_create != initial_tracks + 1:
        fail(
            f"Track count mismatch after create: expected {initial_tracks + 1}, "
            f"got {tracks_after_create}"
        )
    print(
        f"   [OK] Track created | guid={create_res['result']['track_guid']} | "
        f"name={created_name!r} | tracks={tracks_after_create}"
    )

    print("4) Testing atomic rollback via test_failing_mutation...")
    fail_res = client.send_job(
        "test_failing_mutation",
        turn_id="phase1-rollback-check",
        description="Intentional failing mutation",
    )
    if fail_res.get("ok"):
        fail(f"test_failing_mutation unexpectedly succeeded: {fail_res}")
    if not fail_res.get("rolled_back"):
        fail(f"Expected rolled_back=True, got: {fail_res}")
    if "Simulated failure" not in str(fail_res.get("error", "")):
        fail(f"Missing expected stacktrace message: {fail_res}")

    after_fail = client.send_job("ping")
    tracks_after_fail = int(after_fail["result"]["track_count"])
    if tracks_after_fail != tracks_after_create:
        fail(
            f"Atomic rollback failed! Track count changed from {tracks_after_create} "
            f"to {tracks_after_fail}"
        )
    print(
        f"   [OK] Rolled back atomically | tracks still {tracks_after_fail} | "
        f"error_code={fail_res.get('error_code')}"
    )

    print("5) Testing PROJECT_MISMATCH guard...")
    mismatch_res = client.send_job(
        "test_create_track",
        {"name": "SHOULD_NOT_EXIST"},
        expected_project_path="C:/nonexistent/wrong.rpp",
        turn_id="phase1-mismatch-check",
    )
    if mismatch_res.get("ok") or mismatch_res.get("error_code") != "PROJECT_MISMATCH":
        fail(f"Expected PROJECT_MISMATCH, got: {mismatch_res}")
    after_mismatch = client.send_job("ping")
    if int(after_mismatch["result"]["track_count"]) != tracks_after_create:
        fail("Track count changed despite PROJECT_MISMATCH!")
    print("   [OK] Rejected safely with PROJECT_MISMATCH.")

    print("\nALL AUTOMATED PHASE 1 CHECKS PASSED!")
    print(
        f"Manual step: Click the 'ai_rollback.lua' toolbar button in REAPER to revert "
        f"'{UTF8_TRACK_NAME}' (turn_id='{TEST_TURN_ID}') in one click."
    )


if __name__ == "__main__":
    main()
