"""Drum MIDI note mapping (General MIDI <-> Addictive Drums 2 XLN Standard Map)."""

from __future__ import annotations

from collections import Counter
from typing import Any

# Verified GM -> Addictive Drums 2 (XLN Standard MIDI Map)
# Critical difference: GM 42 is Closed Hi-Hat, whereas AD2 42 is Snare Sidestick!
GM_TO_AD2: dict[int, int] = {
    # Kick
    35: 36,  # Acoustic Bass Drum -> Kick
    36: 36,  # Bass Drum 1 -> Kick
    # Snare
    38: 38,  # Acoustic Snare -> Snare Open Hit
    40: 37,  # Electric Snare / Rimshot -> Snare Rimshot
    37: 42,  # Side Stick -> Snare SideStick
    39: 44,  # Hand Clap / Rim -> Snare RimClick
    # Hi-Hat
    42: 49,  # Closed Hi-Hat -> Hi-Hat Closed 1 Tip
    44: 48,  # Pedal Hi-Hat -> Hi-Hat Pedal Closed
    46: 55,  # Open Hi-Hat -> Hi-Hat Open B
    # Toms
    41: 65,  # Low Floor Tom -> Tom 4 (Floor 2)
    43: 67,  # High Floor Tom -> Tom 3 (Floor 1)
    45: 69,  # Low Tom -> Tom 2 (Rack 2)
    47: 69,  # Low-Mid Tom -> Tom 2 (Rack 2)
    48: 71,  # Hi-Mid Tom -> Tom 1 (Rack 1)
    50: 71,  # High Tom -> Tom 1 (Rack 1)
    # Cymbals / Crashes
    49: 77,  # Crash Cymbal 1 -> Cymbal 1 Hit
    57: 79,  # Crash Cymbal 2 -> Cymbal 2 Hit
    55: 81,  # Splash Cymbal -> Cymbal 3 Hit
    52: 81,  # Chinese Cymbal -> Cymbal 3 Hit
    # Ride
    51: 60,  # Ride Cymbal 1 -> Ride 1 Tip
    59: 60,  # Ride Cymbal 2 -> Ride 1 Tip
    53: 61,  # Ride Bell -> Ride 1 Bell
}

_AD2_PIECE_CATEGORY: dict[int, str] = {
    36: "kick",
    37: "snare",
    38: "snare",
    39: "snare",
    40: "snare",
    41: "snare",
    42: "snare",
    43: "snare",
    44: "snare",
    48: "hihat",
    49: "hihat",
    50: "hihat",
    51: "hihat",
    52: "hihat",
    53: "hihat",
    54: "hihat",
    55: "hihat",
    56: "hihat",
    57: "hihat",
    58: "hihat",
    59: "hihat",
    60: "ride",
    61: "ride",
    62: "ride",
    63: "ride",
    65: "tom",
    66: "tom",
    67: "tom",
    68: "tom",
    69: "tom",
    70: "tom",
    71: "tom",
    72: "tom",
    77: "crash",
    78: "crash",
    79: "crash",
    80: "crash",
    81: "crash",
    82: "crash",
    84: "ride",
    85: "ride",
    86: "ride",
    87: "ride",
    89: "crash",
    90: "crash",
}

_GM_PIECE_CATEGORY: dict[int, str] = {
    35: "kick",
    36: "kick",
    37: "snare",
    38: "snare",
    39: "snare",
    40: "snare",
    41: "tom",
    42: "hihat",
    43: "tom",
    44: "hihat",
    45: "tom",
    46: "hihat",
    47: "tom",
    48: "tom",
    49: "crash",
    50: "tom",
    51: "ride",
    52: "crash",
    53: "ride",
    55: "crash",
    57: "crash",
    59: "ride",
}


def map_drum_pitch(pitch: int, target_map: str = "ad2") -> int:
    """Map a GM drum MIDI note number to the requested target drum map ('ad2' or 'gm')."""
    p = max(0, min(127, int(pitch)))
    mode = (target_map or "ad2").strip().lower()
    if mode == "gm":
        return p
    if mode == "ad2":
        return GM_TO_AD2.get(p, p)
    raise ValueError(f"Unsupported drum_map '{target_map}' (expected 'ad2' or 'gm')")


def apply_drum_map(
    notes: list[dict[str, Any]],
    target_map: str = "ad2",
    *,
    normalize_channel_zero: bool = True,
    only_drum_channel: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Map drum note pitches and return (mapped_notes, kit_piece_histogram)."""
    mode = (target_map or "ad2").strip().lower()
    if mode not in ("ad2", "gm"):
        raise ValueError(f"Unsupported drum_map '{target_map}' (expected 'ad2' or 'gm')")

    cat_table = _AD2_PIECE_CATEGORY if mode == "ad2" else _GM_PIECE_CATEGORY
    histogram: Counter[str] = Counter()
    mapped: list[dict[str, Any]] = []
    remapped_count = 0

    for note in notes:
        item = dict(note)
        ch = int(item.get("channel", 0))
        orig_pitch = int(item["pitch"])
        if only_drum_channel and ch != 9:
            mapped.append(item)
            continue

        new_pitch = map_drum_pitch(orig_pitch, mode)
        if new_pitch != orig_pitch:
            remapped_count += 1
        item["pitch"] = new_pitch
        if normalize_channel_zero:
            item["channel"] = 0
        histogram[cat_table.get(new_pitch, "other")] += 1
        mapped.append(item)

    stats: dict[str, Any] = {
        "drum_map": mode,
        "remapped_notes": remapped_count,
        "histogram": {
            key: int(histogram.get(key, 0))
            for key in ("kick", "snare", "hihat", "tom", "crash", "ride", "other")
        },
    }
    return mapped, stats
