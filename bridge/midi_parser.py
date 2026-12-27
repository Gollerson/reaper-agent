"""Pure-stdlib Standard MIDI File (SMF Format 0 & 1) parser and test writer."""

from __future__ import annotations

import bisect
import struct
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

DEFAULT_MPQ = 500_000  # 120.0 BPM (microseconds per quarter note)


def _read_vlq(data: bytes, pos: int, end: int) -> tuple[int, int]:
    value = 0
    for _ in range(4):
        if pos >= end:
            raise ValueError("Unexpected end of MIDI track while reading VLQ")
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not (byte & 0x80):
            return value, pos
    raise ValueError("VLQ exceeds 4 bytes in MIDI track")


def _encode_vlq(value: int) -> bytes:
    if value < 0:
        raise ValueError(f"VLQ value must be >= 0, got {value}")
    chunks = [value & 0x7F]
    value >>= 7
    while value:
        chunks.append((value & 0x7F) | 0x80)
        value >>= 7
    chunks.reverse()
    return bytes(chunks)


class _TempoMap:
    def __init__(self, tpq: int, raw_changes: list[tuple[int, int]]) -> None:
        self.tpq = tpq
        # Deduplicate per tick so the last event at a given tick wins.
        by_tick: dict[int, int] = {0: DEFAULT_MPQ}
        for tick, mpq in sorted(raw_changes, key=lambda item: item[0]):
            if tick >= 0 and mpq > 0:
                by_tick[tick] = mpq

        self.ticks: list[int] = sorted(by_tick)
        self.mpqs: list[int] = [by_tick[t] for t in self.ticks]
        self.secs: list[float] = [0.0]

        for i in range(1, len(self.ticks)):
            dt_ticks = self.ticks[i] - self.ticks[i - 1]
            dt_sec = (dt_ticks / self.tpq) * (self.mpqs[i - 1] / 1_000_000.0)
            self.secs.append(self.secs[-1] + dt_sec)

    def tick_to_sec(self, tick: int) -> float:
        idx = bisect.bisect_right(self.ticks, tick) - 1
        if idx < 0:
            idx = 0
        dt_ticks = tick - self.ticks[idx]
        return self.secs[idx] + (dt_ticks / self.tpq) * (self.mpqs[idx] / 1_000_000.0)


def parse_midi_file(path: Path | str) -> dict[str, Any]:
    """Parse an SMF Format 0 or Format 1 .mid file into seconds-based events."""
    midi_path = Path(path)
    data = midi_path.read_bytes()
    if len(data) < 14 or data[:4] != b"MThd":
        raise ValueError(f"Not a valid Standard MIDI File: {midi_path}")

    header_len, fmt, ntracks, division = struct.unpack(">IHHH", data[4:14])
    if header_len < 6:
        raise ValueError(f"Invalid SMF header length: {header_len}")
    if fmt not in (0, 1):
        raise ValueError(f"Unsupported SMF format {fmt} (only Format 0 and 1 are supported)")
    if division & 0x8000:
        raise ValueError("SMPTE time division is not supported (expected PPQ)")
    if division == 0:
        raise ValueError("Invalid MIDI division (0 PPQ)")

    tpq = division
    pos = 8 + header_len
    tempo_changes: list[tuple[int, int]] = []
    notes_ticks: list[dict[str, int]] = []
    ccs_ticks: list[dict[str, int]] = []
    pbs_ticks: list[dict[str, int]] = []
    max_tick = 0
    parsed_tracks = 0

    while parsed_tracks < ntracks and pos + 8 <= len(data):
        chunk_id = data[pos : pos + 4]
        chunk_len = struct.unpack(">I", data[pos + 4 : pos + 8])[0]
        pos += 8
        chunk_end = pos + chunk_len
        if chunk_end > len(data):
            raise ValueError(f"Truncated MIDI chunk '{chunk_id.decode('latin1', 'replace')}'")

        if chunk_id != b"MTrk":
            pos = chunk_end
            continue

        parsed_tracks += 1
        tick = 0
        running_status: int | None = None
        active: dict[tuple[int, int], deque[tuple[int, int]]] = defaultdict(deque)
        cur = pos

        while cur < chunk_end:
            delta, cur = _read_vlq(data, cur, chunk_end)
            tick += delta
            if tick > max_tick:
                max_tick = tick

            if cur >= chunk_end:
                raise ValueError("Unexpected end of MIDI track after delta time")

            peek = data[cur]
            if peek == 0xFF:
                running_status = None
                cur += 1
                if cur >= chunk_end:
                    raise ValueError("Unexpected end of MIDI meta event")
                meta_type = data[cur]
                cur += 1
                meta_len, cur = _read_vlq(data, cur, chunk_end)
                meta_end = cur + meta_len
                if meta_end > chunk_end:
                    raise ValueError("Truncated MIDI meta event payload")
                if meta_type == 0x51 and meta_len == 3:
                    mpq = (data[cur] << 16) | (data[cur + 1] << 8) | data[cur + 2]
                    tempo_changes.append((tick, mpq))
                cur = meta_end
                if meta_type == 0x2F:
                    break
                continue

            if peek in (0xF0, 0xF7):
                running_status = None
                cur += 1
                sysex_len, cur = _read_vlq(data, cur, chunk_end)
                cur += sysex_len
                if cur > chunk_end:
                    raise ValueError("Truncated MIDI SysEx event")
                continue

            if peek & 0x80:
                status = peek
                cur += 1
                if status < 0xF0:
                    running_status = status
            else:
                if running_status is None:
                    raise ValueError(f"MIDI data byte 0x{peek:02X} without running status")
                status = running_status

            msg_type = status & 0xF0
            channel = status & 0x0F

            if msg_type in (0xC0, 0xD0):
                if cur + 1 > chunk_end:
                    raise ValueError("Truncated 1-byte MIDI channel message")
                cur += 1
                continue

            if cur + 2 > chunk_end:
                raise ValueError("Truncated 2-byte MIDI channel message")
            d1 = data[cur] & 0x7F
            d2 = data[cur + 1] & 0x7F
            cur += 2

            if msg_type == 0x90 and d2 > 0:
                active[(channel, d1)].append((tick, d2))
            elif msg_type == 0x80 or (msg_type == 0x90 and d2 == 0):
                queue = active[(channel, d1)]
                if queue:
                    on_tick, vel = queue.popleft()
                    notes_ticks.append(
                        {
                            "start_tick": on_tick,
                            "end_tick": max(on_tick, tick),
                            "pitch": d1,
                            "velocity": vel,
                            "channel": channel,
                        }
                    )
            elif msg_type == 0xB0:
                ccs_ticks.append(
                    {
                        "tick": tick,
                        "cc": d1,
                        "value": d2,
                        "channel": channel,
                    }
                )
            elif msg_type == 0xE0:
                pb_val = (d2 << 7) | d1
                pbs_ticks.append(
                    {
                        "tick": tick,
                        "value": pb_val,
                        "channel": channel,
                    }
                )

        # Close any dangling active notes at track end
        for (channel, pitch), queue in active.items():
            while queue:
                on_tick, vel = queue.popleft()
                notes_ticks.append(
                    {
                        "start_tick": on_tick,
                        "end_tick": max(on_tick, tick),
                        "pitch": pitch,
                        "velocity": vel,
                        "channel": channel,
                    }
                )

        pos = chunk_end

    tempo_map = _TempoMap(tpq, tempo_changes)

    notes = [
        {
            "start_sec": round(tempo_map.tick_to_sec(n["start_tick"]), 6),
            "end_sec": round(tempo_map.tick_to_sec(n["end_tick"]), 6),
            "pitch": n["pitch"],
            "velocity": n["velocity"],
            "channel": n["channel"],
        }
        for n in sorted(
            notes_ticks, key=lambda x: (x["start_tick"], x["channel"], x["pitch"])
        )
    ]
    ccs = [
        {
            "time_sec": round(tempo_map.tick_to_sec(c["tick"]), 6),
            "cc": c["cc"],
            "value": c["value"],
            "channel": c["channel"],
        }
        for c in sorted(ccs_ticks, key=lambda x: (x["tick"], x["channel"], x["cc"]))
    ]
    pitch_bends = [
        {
            "time_sec": round(tempo_map.tick_to_sec(pb["tick"]), 6),
            "value": pb["value"],
            "channel": pb["channel"],
        }
        for pb in sorted(pbs_ticks, key=lambda x: (x["tick"], x["channel"]))
    ]

    duration_sec = round(tempo_map.tick_to_sec(max_tick), 6)
    return {
        "duration_sec": duration_sec,
        "notes": notes,
        "ccs": ccs,
        "pitch_bends": pitch_bends,
    }


def _pack_track(raw_events: list[tuple[int, int, bytes]]) -> bytes:
    """Pack sorted (tick, prio, message_bytes) events into an MTrk chunk."""
    raw_events_sorted = sorted(raw_events, key=lambda e: (e[0], e[1]))
    buf = bytearray()
    prev_tick = 0
    for tick, _prio, msg in raw_events_sorted:
        delta = max(0, tick - prev_tick)
        buf.extend(_encode_vlq(delta))
        buf.extend(msg)
        prev_tick = tick
    buf.extend(_encode_vlq(0))
    buf.extend(b"\xFF\x2F\x00")
    return b"MTrk" + struct.pack(">I", len(buf)) + bytes(buf)


def write_simple_midi_file(
    path: Path | str,
    notes: list[dict[str, Any]],
    ccs: list[dict[str, Any]] | None = None,
    pitch_bends: list[dict[str, Any]] | None = None,
    *,
    bpm: float = 120.0,
    tpq: int = 480,
    tempo_changes: list[tuple[int, float]] | None = None,
    format_type: int = 0,
) -> Path:
    """Write a clean SMF Format 0 or 1 .mid file (used for tests & live fixtures)."""
    if format_type not in (0, 1):
        raise ValueError(f"format_type must be 0 or 1, got {format_type}")
    if bpm <= 0:
        raise ValueError(f"bpm must be > 0, got {bpm}")

    # Build tempo map for sec -> tick conversion
    changes_tick_bpm: list[tuple[int, float]] = [(0, bpm)]
    if tempo_changes:
        changes_tick_bpm.extend(sorted(tempo_changes, key=lambda item: item[0]))

    dedup: dict[int, float] = {}
    for tick, t_bpm in changes_tick_bpm:
        if t_bpm <= 0:
            raise ValueError(f"Invalid tempo BPM: {t_bpm}")
        dedup[max(0, int(tick))] = float(t_bpm)
    ordered_tempos = sorted(dedup.items())

    tempo_events: list[tuple[int, int, bytes]] = []
    segs: list[tuple[float, int, float]] = []  # (start_sec, start_tick, mpq)
    acc_sec = 0.0
    for idx, (t_tick, t_bpm) in enumerate(ordered_tempos):
        mpq = int(round(60_000_000.0 / t_bpm))
        tempo_events.append(
            (
                t_tick,
                0,
                bytes([0xFF, 0x51, 0x03, (mpq >> 16) & 0xFF, (mpq >> 8) & 0xFF, mpq & 0xFF]),
            )
        )
        if idx > 0:
            prev_tick = ordered_tempos[idx - 1][0]
            prev_mpq = segs[-1][2]
            acc_sec += ((t_tick - prev_tick) / tpq) * (prev_mpq / 1_000_000.0)
        segs.append((acc_sec, t_tick, float(mpq)))

    def sec_to_tick(sec: float) -> int:
        seg = segs[0]
        for candidate in segs:
            if candidate[0] <= sec:
                seg = candidate
            else:
                break
        dt_sec = max(0.0, sec - seg[0])
        return seg[1] + int(round((dt_sec * 1_000_000.0 / seg[2]) * tpq))

    data_events: list[tuple[int, int, bytes]] = []
    for note in notes:
        ch = max(0, min(15, int(note.get("channel", 0))))
        pitch = max(0, min(127, int(note["pitch"])))
        vel = max(1, min(127, int(note.get("velocity", 100))))
        on_tick = sec_to_tick(float(note["start_sec"]))
        off_tick = max(on_tick + 1, sec_to_tick(float(note["end_sec"])))
        data_events.append((on_tick, 3, bytes([0x90 + ch, pitch, vel])))
        data_events.append((off_tick, 1, bytes([0x80 + ch, pitch, 0])))

    for cc in ccs or []:
        ch = max(0, min(15, int(cc.get("channel", 0))))
        num = max(0, min(127, int(cc["cc"])))
        val = max(0, min(127, int(cc["value"])))
        t_tick = sec_to_tick(float(cc["time_sec"]))
        data_events.append((t_tick, 2, bytes([0xB0 + ch, num, val])))

    for pb in pitch_bends or []:
        ch = max(0, min(15, int(pb.get("channel", 0))))
        val = max(0, min(16383, int(pb["value"])))
        lsb = val & 0x7F
        msb = (val >> 7) & 0x7F
        t_tick = sec_to_tick(float(pb["time_sec"]))
        data_events.append((t_tick, 2, bytes([0xE0 + ch, lsb, msb])))

    if format_type == 0:
        tracks = [_pack_track(tempo_events + data_events)]
    else:
        tracks = [_pack_track(tempo_events), _pack_track(data_events)]

    header = b"MThd" + struct.pack(">IHHH", 6, format_type, len(tracks), tpq)
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header + b"".join(tracks))
    return out_path
