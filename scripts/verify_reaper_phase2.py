"""Live Phase 2 verification against a running REAPER instance with agent_worker.lua."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from bridge.ipc_client import ReaperIpcClient  # noqa: E402
from bridge.midi_parser import write_simple_midi_file  # noqa: E402
from bridge.service import ReaperBridgeService  # noqa: E402


def fail(message: str) -> None:
    print(f"[FAIL] {message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> None:
    client = ReaperIpcClient(ROOT_DIR)
    service = ReaperBridgeService(client)

    print("1) Reading lean state snapshot...")
    snap_res = service.get_state_snapshot()
    if not snap_res.get("ok"):
        fail(f"get_state_snapshot failed: {snap_res}")
    snap = snap_res["result"]
    print(
        f"   [OK] bpm={snap['project']['bpm']} | "
        f"tracks={snap['project']['track_count']} | "
        f"state_hash={snap['state_hash']} | "
        f"time_sel_active={snap['ui_context']['time_selection']['active']}"
    )

    print("2) Creating temporary target track for patch & MIDI routing...")
    create_res = client.send_job(
        "test_create_track",
        {"name": "Phase2 Target Instrument"},
        turn_id="phase2-verify",
        description="Create Phase 2 target track",
    )
    if not create_res.get("ok"):
        fail(f"test_create_track failed: {create_res}")
    target_guid = create_res["result"]["track_guid"]
    print(f"   [OK] target_guid={target_guid}")

    print("3) Reading target track values from snapshot...")
    snap2_res = service.get_state_snapshot()
    if not snap2_res.get("ok"):
        fail(f"snapshot after track creation failed: {snap2_res}")
    tracks = {t["track_guid"]: t for t in snap2_res["result"]["tracks"]}
    target = tracks.get(target_guid)
    if not target:
        fail(f"Target track {target_guid} not found in snapshot")
    before_db = float(target["volume_db"])
    before_pan = float(target["pan"])
    before_mute = bool(target["mute"])

    print("4) Applying transactional track_param patch (volume_db, pan, mute)...")
    patch_res = service.apply_param_patch(
        [
            {
                "type": "track_param",
                "track_guid": target_guid,
                "field": "volume_db",
                "before": before_db,
                "after": -6.0,
            },
            {
                "type": "track_param",
                "track_guid": target_guid,
                "field": "pan",
                "before": before_pan,
                "after": 0.25,
            },
            {
                "type": "track_param",
                "track_guid": target_guid,
                "field": "mute",
                "before": before_mute,
                "after": True,
            },
        ],
        expected_state_hash=snap2_res["result"]["state_hash"],
        turn_id="phase2-verify",
        description="Patch Phase 2 target track params",
    )
    if not patch_res.get("ok"):
        fail(f"apply_param_patch failed: {patch_res}")
    results = patch_res["result"]["results"]
    print(
        f"   [OK] Patched {patch_res['result']['applied_count']} params: "
        + ", ".join(f"{r['field']}={r['actual_display']}" for r in results)
    )

    print("5) Verifying optimistic-lock rejection on stale 'before' value...")
    stale_res = service.apply_param_patch(
        [
            {
                "type": "track_param",
                "track_guid": target_guid,
                "field": "pan",
                "before": -0.9,  # stale/wrong
                "after": 0.0,
            }
        ],
        turn_id="phase2-stale-check",
    )
    if stale_res.get("ok"):
        fail(f"Stale patch unexpectedly succeeded: {stale_res}")
    if "optimistic-lock mismatch" not in str(stale_res.get("error", "")):
        fail(f"Unexpected error for stale patch: {stale_res}")
    print("   [OK] Rejected stale patch without modifying REAPER.")

    print("6) Staging generated .mid file (C-major triad + CC64 sustain)...")
    with tempfile.TemporaryDirectory() as tmpdir:
        mid_path = Path(tmpdir) / "phase2_piano.mid"
        write_simple_midi_file(
            mid_path,
            notes=[
                {"start_sec": 0.0, "end_sec": 1.0, "pitch": 60, "velocity": 96},
                {"start_sec": 0.0, "end_sec": 1.0, "pitch": 64, "velocity": 92},
                {"start_sec": 0.0, "end_sec": 1.0, "pitch": 67, "velocity": 94},
            ],
            ccs=[
                {"time_sec": 0.0, "cc": 64, "value": 127},
                {"time_sec": 1.1, "cc": 64, "value": 0},
            ],
            bpm=120.0,
            format_type=1,
        )
        stage_res = service.apply_stage_midi(
            "Phase2 Piano",
            start_sec=0.0,
            midi_path=str(mid_path),
            route_to_track_guid=target_guid,
            turn_id="phase2-verify",
        )
    if not stage_res.get("ok"):
        fail(f"apply_stage_midi failed: {stage_res}")
    s_info = stage_res["result"]
    print(
        f"   [OK] Staged '{s_info['stage_track_name']}' | "
        f"notes={s_info['note_count']} ccs={s_info['cc_count']} | "
        f"send_created={s_info['send_created']}"
    )

    print("7) Verifying MIDI-only send in snapshot...")
    snap3_res = service.get_state_snapshot()
    if not snap3_res.get("ok"):
        fail(f"final snapshot failed: {snap3_res}")
    stage_track = next(
        (
            t
            for t in snap3_res["result"]["tracks"]
            if t["track_guid"] == s_info["stage_track_guid"]
        ),
        None,
    )
    if not stage_track:
        fail("Staged track missing from snapshot")
    midi_sends = [
        s
        for s in stage_track["sends"]
        if s["dest_track_guid"] == target_guid
        and s["src_chan"] == -1
        and s["midi_flags"] == 0
    ]
    if not midi_sends:
        fail(
            f"Expected MIDI-only send (src_chan=-1, midi_flags=0) to {target_guid}, "
            f"got sends={stage_track['sends']}"
        )
    print("   [OK] Verified MIDI-only send (src_chan=-1, midi_flags=0).")

    print("\nALL AUTOMATED PHASE 2 CHECKS PASSED!")
    print(
        "Tip: Click 'ai_rollback.lua' in REAPER to revert the whole 'phase2-verify' turn in one click."
    )


if __name__ == "__main__":
    main()
