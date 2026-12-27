---
name: automation-fx
description: Expert REAPER envelope automation (track volume rides, panning motion, FX parameter sweeps) and FX chain design using apply_param_patch and get_state_snapshot. Load whenever adding automation, filter sweeps, risers, fade-ins/outs, or dynamic FX movement.
---

# Automation Envelopes & Dynamic FX Design in REAPER

## 1. Supported Envelope Targets (`envelope_points`)
Use `apply_param_patch` with `type: "envelope_points"`:
- **`track_volume`** (`value_db`, `-150` to `+12 dB`):
  - **Critical REAPER behavior:** Creating a brand-new Volume envelope moves the track fader to `0 dB` and transfers level control to the envelope. Therefore `value_db` points represent the **absolute** track volume in dB. Always read the track's current `volume_db` from `get_state_snapshot` first and anchor your curve around that level (never default to `0 dB` unless the track was already at `0 dB`!).
- **`track_pan`** (`value`, `-1.0` full Left to `+1.0` full Right):
  - Standard left-negative / right-positive convention (the worker handles REAPER's internal inverted pan envelope automatically).
- **`fx_param`** (`fx_guid` + `param_index` + `value_norm` `0.0–1.0`):
  - Automates **any** parameter of **any** plugin on the track (filter cutoff, resonance, reverb wet, delay feedback, chorus depth, synth envelope, EQ band gain/frequency).

## 2. Never Guess Normalized Parameter Curves
- Before automating an `fx_param`, ALWAYS inspect the FX via `get_state_snapshot(track_guids=[...], fx_guids=[...], include_fx_params=True)` (or `param_query`) and read the actual `display_value` strings!
- Many plugins use non-linear or surprising scaling (e.g., linear ms up to 5000–10000 ms, cents centered at `0.5`, or logarithmic Hz). If unsure of a target value, test-patch or verify the readback `actual_display` string before writing a long automation curve.

## 3. Curve Shapes (`shape` & `tension`)
Choose shapes deliberately for musical motion instead of stiff triangles:
- `0` **Linear:** steady ramps, clean crossfades.
- `1` **Square:** instant beat-synced toggles (bypass/wet snaps on beat 1, rhythmic gating).
- `2` **Slow start/end (S-curve):** natural vocal/instrument volume swells and smooth pan sweeps.
- `3` **Fast start:** punchy decay after an impact or quick ducking recovery.
- `4` **Fast end:** exponential build-ups, filter-open risers, and tension swells into a drop.
- `5` **Bezier:** custom curvature with `tension` (`-1.0` to `+1.0`).

## 4. High-Impact Musical Automation Patterns
- **Boundary anchors:** Always place baseline anchor points at the start and end of an automated section (e.g. `clear_range: true` over `[t_start, t_end]`) so the rest of the song stays at its intended level/tone.
- **Section contrast:** Pull accompaniment tracks `-1.5` to `-3 dB` in verses and lift `+1.5` to `+2.5 dB` in choruses. A subtle `-1.5` to `-2.5 dB` dip in the last 1–2 beats before a drop makes the impact feel huge.
- **Filter sweeps:** For dramatic synth/pad builds, sweep a resonant low-pass cutoff (e.g. `JS: Filters/resonantlowpass`, `JS: Liteon/moog24db`, or a VST filter) slowly upward over 4–8 bars using `shape: 4`, while gently easing resonance back at the peak to avoid piercing spikes.
- **Throw & clear FX:** Ramp reverb or delay `wet` up on the final beat of a phrase, then snap it back down (`shape: 1` or 50 ms ramp) on beat 1 of the next bar so the groove stays crisp.
- **Stereo movement:** Gently automate `track_pan` (`-0.45` ↔ `+0.45`) on secondary arps, bells, or percussion layers while keeping kick, sub-bass, and lead centered.
