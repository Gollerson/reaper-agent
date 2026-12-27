"""Deterministic MIDI post-processing: TempoGrid, Cleanup, CC-Thinning, Groove-Lock."""

from __future__ import annotations

import bisect
import math
from collections import defaultdict
from typing import Any

from ml.drum_maps import apply_drum_map


class TempoGrid:
    """Piecewise-linear timeline <-> beat mapping anchored to REAPER's tempo map."""

    def __init__(
        self,
        *,
        bpm: float = 120.0,
        timesig_num: int = 4,
        timesig_denom: int = 4,
        tempo_markers: list[dict[str, Any]] | None = None,
    ) -> None:
        base_bpm = float(bpm) if bpm and float(bpm) > 0 else 120.0
        self.timesig_num = int(timesig_num) if timesig_num else 4
        self.timesig_denom = int(timesig_denom) if timesig_denom else 4

        by_time: dict[float, float] = {0.0: base_bpm}
        for marker in tempo_markers or []:
            try:
                t_sec = float(marker.get("time_sec", 0.0))
                m_bpm = float(marker.get("bpm", 0.0))
            except (TypeError, ValueError):
                continue
            if t_sec >= 0.0 and m_bpm > 0.0:
                by_time[t_sec] = m_bpm

        self.times: list[float] = sorted(by_time)
        self.bpms: list[float] = [by_time[t] for t in self.times]
        self.beats: list[float] = [0.0]

        for i in range(1, len(self.times)):
            dt_sec = self.times[i] - self.times[i - 1]
            dt_beats = dt_sec * (self.bpms[i - 1] / 60.0)
            self.beats.append(self.beats[-1] + dt_beats)

    def sec_to_beat(self, sec: float) -> float:
        s = max(0.0, float(sec))
        idx = bisect.bisect_right(self.times, s) - 1
        if idx < 0:
            idx = 0
        dt_sec = s - self.times[idx]
        return self.beats[idx] + dt_sec * (self.bpms[idx] / 60.0)

    def beat_to_sec(self, beat: float) -> float:
        b = max(0.0, float(beat))
        idx = bisect.bisect_right(self.beats, b) - 1
        if idx < 0:
            idx = 0
        dt_beats = b - self.beats[idx]
        return self.times[idx] + dt_beats * (60.0 / self.bpms[idx])

    def nearest_grid_sec(self, time_sec: float, subdivision_beats: float = 0.25) -> float:
        sub = max(0.03125, float(subdivision_beats))
        beat = self.sec_to_beat(time_sec)
        snapped_beat = round(beat / sub) * sub
        return self.beat_to_sec(max(0.0, snapped_beat))


def _resolve_overlaps(
    notes: list[dict[str, Any]],
    min_gap_sec: float = 0.005,
    min_keep_sec: float = 0.005,
) -> tuple[list[dict[str, Any]], int]:
    """Trim overlapping notes of the same (channel, pitch)."""
    grouped: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for n in notes:
        grouped[(int(n.get("channel", 0)), int(n["pitch"]))].append(dict(n))

    trimmed = 0
    result: list[dict[str, Any]] = []
    for bucket in grouped.values():
        bucket.sort(key=lambda x: (float(x["start_sec"]), float(x["end_sec"])))
        for i in range(len(bucket) - 1):
            cur = bucket[i]
            nxt = bucket[i + 1]
            max_end = float(nxt["start_sec"]) - min_gap_sec
            if float(cur["end_sec"]) > max_end:
                new_end = max(float(cur["start_sec"]) + min_keep_sec, max_end)
                cur["end_sec"] = round(new_end, 6)
                trimmed += 1
        result.extend(bucket)

    result.sort(key=lambda x: (float(x["start_sec"]), int(x.get("channel", 0)), int(x["pitch"])))
    return result, trimmed


def cleanup_notes(
    notes: list[dict[str, Any]],
    *,
    min_duration_sec: float = 0.03,
    min_velocity: int = 12,
    min_gap_sec: float = 0.005,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Filter ghost/micro notes and trim same-pitch overlaps."""
    kept: list[dict[str, Any]] = []
    dropped_short = 0
    dropped_quiet = 0

    for n in notes:
        start = max(0.0, float(n["start_sec"]))
        end = max(start, float(n["end_sec"]))
        vel = int(n.get("velocity", 64))
        pitch = max(0, min(127, int(n["pitch"])))
        ch = max(0, min(15, int(n.get("channel", 0))))

        if vel < min_velocity:
            dropped_quiet += 1
            continue
        if (end - start) < min_duration_sec:
            dropped_short += 1
            continue

        kept.append(
            {
                "start_sec": round(start, 6),
                "end_sec": round(end, 6),
                "pitch": pitch,
                "velocity": max(1, min(127, vel)),
                "channel": ch,
            }
        )

    resolved, overlaps_trimmed = _resolve_overlaps(kept, min_gap_sec=min_gap_sec)
    stats = {
        "input_notes": len(notes),
        "output_notes": len(resolved),
        "dropped_short": dropped_short,
        "dropped_quiet": dropped_quiet,
        "overlaps_trimmed": overlaps_trimmed,
    }
    return resolved, stats


def thin_ccs(
    ccs: list[dict[str, Any]],
    *,
    min_interval_sec: float = 0.015,
    min_delta: int = 2,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Thin dense CC streams while preserving first/last and 0/127 pedal edges."""
    if not ccs:
        return [], {"input_ccs": 0, "output_ccs": 0, "dropped_ccs": 0}

    grouped: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for c in ccs:
        grouped[(int(c.get("channel", 0)), int(c["cc"]))].append(
            {
                "time_sec": round(max(0.0, float(c["time_sec"])), 6),
                "cc": max(0, min(127, int(c["cc"]))),
                "value": max(0, min(127, int(c["value"]))),
                "channel": max(0, min(15, int(c.get("channel", 0)))),
            }
        )

    out: list[dict[str, Any]] = []
    for bucket in grouped.values():
        bucket.sort(key=lambda x: float(x["time_sec"]))
        last_kept: dict[str, Any] | None = None
        last_idx = len(bucket) - 1
        for i, ev in enumerate(bucket):
            if i == 0 or i == last_idx or ev["value"] in (0, 127):
                out.append(ev)
                last_kept = ev
                continue
            assert last_kept is not None
            dt = ev["time_sec"] - last_kept["time_sec"]
            dv = abs(ev["value"] - last_kept["value"])
            if dt >= min_interval_sec and dv >= min_delta:
                out.append(ev)
                last_kept = ev

    out.sort(key=lambda x: (float(x["time_sec"]), int(x["channel"]), int(x["cc"])))
    return out, {
        "input_ccs": len(ccs),
        "output_ccs": len(out),
        "dropped_ccs": len(ccs) - len(out),
    }


def apply_groove_lock(
    notes: list[dict[str, Any]],
    *,
    groove_strength: float = 0.0,
    max_shift_ms: float = 25.0,
    tempo_grid: TempoGrid | None = None,
    reference_onsets_sec: list[float] | None = None,
    grid_subdivision: float = 0.25,
    clip_start_sec: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Softly pull note onsets toward reference onsets or REAPER's tempo grid."""
    strength = max(0.0, min(1.0, float(groove_strength)))
    max_shift_sec = max(0.0, float(max_shift_ms) / 1000.0)

    if strength <= 0.0 or max_shift_sec <= 0.0 or not notes:
        return [dict(n) for n in notes], {
            "groove_strength": strength,
            "max_shift_ms": round(max_shift_sec * 1000.0, 2),
            "shifted_count": 0,
            "clamped_count": 0,
            "mean_abs_shift_ms": 0.0,
            "max_abs_shift_ms": 0.0,
        }

    ref_sorted = sorted(float(t) for t in reference_onsets_sec) if reference_onsets_sec else []
    grid = tempo_grid or TempoGrid()
    shifted_notes: list[dict[str, Any]] = []
    shifts_ms: list[float] = []
    clamped_count = 0

    for n in notes:
        orig_start = max(0.0, float(n["start_sec"]))
        orig_end = max(orig_start, float(n["end_sec"]))
        dur = orig_end - orig_start

        target_rel: float | None = None
        if ref_sorted:
            pos = bisect.bisect_left(ref_sorted, orig_start)
            candidates: list[float] = []
            if pos < len(ref_sorted):
                candidates.append(ref_sorted[pos])
            if pos > 0:
                candidates.append(ref_sorted[pos - 1])
            nearest_ref = min(candidates, key=lambda c: abs(c - orig_start))
            if abs(nearest_ref - orig_start) <= (2.0 * max_shift_sec):
                target_rel = nearest_ref

        if target_rel is None:
            abs_target = grid.nearest_grid_sec(
                clip_start_sec + orig_start, subdivision_beats=grid_subdivision
            )
            target_rel = abs_target - clip_start_sec

        desired_shift = (target_rel - orig_start) * strength
        if abs(desired_shift) > max_shift_sec:
            shift = math.copysign(max_shift_sec, desired_shift)
            clamped_count += 1
        else:
            shift = desired_shift

        new_start = max(0.0, orig_start + shift)
        actual_shift_ms = abs(new_start - orig_start) * 1000.0
        shifts_ms.append(actual_shift_ms)

        shifted = dict(n)
        shifted["start_sec"] = round(new_start, 6)
        shifted["end_sec"] = round(new_start + dur, 6)
        shifted_notes.append(shifted)

    resolved, overlaps_after = _resolve_overlaps(shifted_notes)
    shifted_count = sum(1 for s in shifts_ms if s >= 0.05)
    mean_shift = (sum(shifts_ms) / len(shifts_ms)) if shifts_ms else 0.0
    max_shift_obs = max(shifts_ms) if shifts_ms else 0.0

    return resolved, {
        "groove_strength": strength,
        "max_shift_ms": round(max_shift_sec * 1000.0, 2),
        "shifted_count": shifted_count,
        "clamped_count": clamped_count,
        "mean_abs_shift_ms": round(mean_shift, 3),
        "max_abs_shift_ms": round(max_shift_obs, 3),
        "overlaps_trimmed_after_snap": overlaps_after,
    }


def postprocess_transcription(
    notes: list[dict[str, Any]],
    ccs: list[dict[str, Any]] | None = None,
    pitch_bends: list[dict[str, Any]] | None = None,
    *,
    instrument_type: str = "poly_multi",
    drum_map: str = "ad2",
    tempo_grid: TempoGrid | None = None,
    groove_strength: float = 0.0,
    max_shift_ms: float = 25.0,
    reference_onsets_sec: list[float] | None = None,
    clip_start_sec: float = 0.0,
    min_duration_sec: float = 0.03,
    min_velocity: int = 12,
) -> dict[str, Any]:
    """Run full deterministic cleanup -> groove-lock -> CC thinning -> drum map."""
    cleaned, cleanup_stats = cleanup_notes(
        notes,
        min_duration_sec=min_duration_sec,
        min_velocity=min_velocity,
    )
    locked, groove_stats = apply_groove_lock(
        cleaned,
        groove_strength=groove_strength,
        max_shift_ms=max_shift_ms,
        tempo_grid=tempo_grid,
        reference_onsets_sec=reference_onsets_sec,
        clip_start_sec=clip_start_sec,
    )
    thinned_ccs, cc_stats = thin_ccs(ccs or [])

    drum_stats: dict[str, Any] | None = None
    final_notes = locked
    if (instrument_type or "").strip().lower() == "drums":
        final_notes, drum_stats = apply_drum_map(locked, target_map=drum_map)

    return {
        "notes": final_notes,
        "ccs": thinned_ccs,
        "pitch_bends": list(pitch_bends or []),
        "summary": {
            "cleanup": cleanup_stats,
            "groove_lock": groove_stats,
            "ccs": cc_stats,
            "drum_map": drum_stats,
        },
    }
