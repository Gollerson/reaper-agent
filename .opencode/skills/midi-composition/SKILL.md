---
name: midi-composition
description: Expert MIDI composition, harmonic voice-leading, phrasing, humanization, velocity dynamics, and CC expression in REAPER using get_track_midi and apply_stage_midi. Load whenever writing, embellishing, harmonizing, or editing MIDI parts.
---

# MIDI Composition & Expressive Programming in REAPER

## 1. Inspect Before Writing
- Always read existing musical context first: call `get_state_snapshot(include_items=True)` to see BPM, tempo markers, track layout, and item spans.
- When embellishing, harmonizing, or adding a counterpoint to an existing track, call `get_track_midi(track_guid, start_sec, end_sec)` on the relevant track(s) first so your notes match the exact key, chord progression, rhythmic feel, and register. Never guess existing harmonies.

## 2. Orchestration & Register Separation
Keep instruments in clear, non-colliding pitch registers so the arrangement breathes before any EQ is touched:
- **Sub / Bass:** `C1–C2` (MIDI `24–48`). Keep monophonic, avoid overlapping tails, and avoid muddy intervals smaller than a fifth below `E2` (MIDI `40`).
- **Warm Pads / Piano Left Hand:** `C2–C4` (MIDI `36–60`). Use open fifths, octaves, or tenth voicings in the low-mid range (`C2–C3`) instead of dense triads.
- **Chords / Piano Right Hand / Keys:** `C3–C5` (MIDI `48–72`). Use extensions (`7th`, `9th`, `11th`, `sus2/sus4`) with clean voice leading.
- **Lead / Bell / Top Melody / Counterpoint:** `C4–C6` (MIDI `60–84`). Leave space around the main vocal/lead motif (call-and-response rather than constant clutter).

## 3. Voice Leading & Musical Form
- **Smooth voice leading:** Move inner chord voices by `0–2` semitones between consecutive chords, keep common tones sustained, and move the bass in contrary motion or strong 4th/5th roots.
- **Phrasing & rests:** Structure melodies in 4-bar or 8-bar antecedent–consequent arcs. Deliberate silence (rests between phrases) creates tension, groove, and memorability.
- **Dynamic arrangement arc:** Vary note density, octave height, and harmonic richness across sections (sparse intro → rhythmic pulse → peak/climax → release/outro).

## 4. Velocity Dynamics & Humanization
Flat, machine-quantized MIDI sounds lifeless. Apply musical expression to every part:
- **Dynamic velocity arcs:** Shape every phrase (`pp 38–52`, `mp 58–72`, `mf 76–92`, `f 96–112`, rare accents `114–120`). Never leave all notes at one constant velocity.
- **Metric hierarchy:** Accent downbeats/backbeats slightly; soften passing notes and off-beats by `12–28` velocity units.
- **Micro-timing:** Add subtle human timing offsets (`±6–18 ms` around grid). For piano, harp, or guitar chords, roll chord notes slightly (`10–25 ms` spread from bottom to top) on expressive downbeats.
- **Articulation & retriggering:**
  - Leave `10–25 ms` gap before repeating the exact same pitch so samplers retrigger cleanly.
  - Use `35–55%` of grid length for staccato/plucks; `95–102%` (slight `15–25 ms` overlap) for monophonic legato synth/string leads.

## 5. Continuous Controllers (CCs)
Include CCs whenever the target instrument responds to them:
- **Piano / Electric Piano / Harp:** `CC64` (Sustain Pedal) — press (`127`) `15–40 ms` *after* chord onset and lift (`0`) cleanly at every harmonic change so chords never blur together.
- **Strings / Brass / Pads / Leads:** `CC1` (Modulation/Dynamics) and `CC11` (Expression) — write smooth 6–12 point swells across held notes and phrases instead of static flat notes.

## 6. Tool Discipline (`apply_stage_midi`) & Instrument Choice
- Always provide explicit `start_sec` and `end_sec` (or `duration_sec`) on every note object, relative to the item's `start_sec`.
- **Prefer real VSTis (Kontakt 8, AD2, etc.) over `ReaSynth`/`ReaSynDr`:** When writing for an existing instrument track, pass `route_to_track_guid` so `[STAGE] <Name>` routes MIDI non-destructively into that instrument immediately. Do NOT silently add `ReaSynth`/`ReaSynDr` on new tracks when Kontakt 8 is available — load the `vsti-drums-routing` skill to check installed Kontakt libraries or saved `.RfxChain` presets.
