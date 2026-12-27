---
name: vsti-drums-routing
description: Expert VSTi routing (Kontakt 8, Addictive Drums 2, samplers), realistic drum programming & drum maps, and Audio-to-MIDI stem transcription via transcribe_stem and apply_stage_midi. Load whenever working with drums, Kontakt/AD2/VSTi routing, or stem transcription.
---

# VSTi Routing, Drum Programming & Stem-to-MIDI in REAPER

## 1. Non-Destructive VSTi Staging (`apply_stage_midi`)
- Never overwrite a musician's main MIDI arrangement directly.
- Always stage new or transcribed MIDI onto a `[STAGE] <Name>` track and pass `route_to_track_guid=<target_vsti_track_guid>`.
- The bridge automatically creates a **MIDI-only Send** (`I_SRCCHAN=-1, I_MIDIFLAGS=0`) into the target VSTi track (Kontakt 8, Addictive Drums 2, Omnisphere, etc.), so the staged part is immediately audible through the user's exact instrument and FX chain while staying 1-click commit/rollback safe.

## 2. Inspecting Heavy VSTis (Kontakt 8 / AD2) Safely
- Heavy samplers expose hundreds or thousands of empty host-automation slots (`#000`–`#511`).
- **Never** call `get_state_snapshot(include_fx_params=True)` broadly on Kontakt 8 or AD2 without narrowing scope.
- Always pass `track_guids=[...]` + `fx_guids=[...]` + a targeted `param_query` (e.g. `"vol|pan|cut|res|rev|atk|rel|mix|overhead|room"`). Empty `#000` dummy slots are filtered out by default.

## 3. Drum Mapping & Realistic Drum Programming
Always check the target track's FX name in `get_state_snapshot` first to choose the right map:
- **Addictive Drums 2 (XLN Audio map — differs from GM!):**
  - Kick: `36` (C2)
  - Snare: `38` Open Hit, `37` Rimshot, `40` Shallow Hit, `42` **Sidestick** *(not Hi-Hat!)*
  - Hi-Hat: `48` Foot Close / Tight, `49` Closed Tip, `51` Closed Shaft, `54` Open A, `55` Open B, `56` Open C
  - Toms: `71` Tom 1 (Hi), `69` Tom 2 (Mid), `67` Tom 3 (Low), `65` Floor Tom
  - Cymbals: `60` Ride Tip, `61` Ride Bell, `77` Crash 1, `79` Crash 2
- **General MIDI (GM) kits:**
  - Kick `36`, Sidestick `37`, Snare `38`, Clap `39`, Closed HH `42`, Pedal HH `44`, Open HH `46`, Toms `50/48/45/43/41`, Crash `49`, Ride `51`.
- **Groove & realism:**
  - Respect human limbs (two hands + two feet — avoid impossible simultaneous hits).
  - Alternate hi-hat velocities (`accent 88–104` on downbeats, `52–68` on off-beats) and add quiet snare ghost notes (`vel 28–45`) on weak 16ths for pocket.
  - Slightly delay backbeat snares (`+4–10 ms`) for laid-back feel; keep kicks tight (`±3 ms`).

## 4. Stem-to-MIDI Transcription Workflow (`transcribe_stem`)
1. Call `get_state_snapshot(include_items=True)` to find the selected audio item's `item_guid` (preferred, as it automatically reads the source WAV, trim bounds, and REAPER's tempo map) or use `audio_path`.
2. Call `transcribe_stem` with the right `instrument_type`:
   - `drums`: set `drum_map="ad2"` for Addictive Drums 2 or `drum_map="gm"` for GM kits.
   - `piano` / `monophonic_lead` / `poly_multi`: for melodic/harmonic stems.
   - Optional groove cleanup: `groove_strength=0.3–0.6` with `max_shift_ms=20–25` tightens timing while preserving human feel.
3. Pass the returned `recommended_stage_args` (or `midi_path`) into `apply_stage_midi` with `route_to_track_guid` pointing to the destination VSTi track.
4. If `transcribe_stem` returns `MODEL_NOT_INSTALLED`, inform the user clearly (in plain German) that the local AI transcription model (`YourMT3+`) hasn't been downloaded yet on this PC.
