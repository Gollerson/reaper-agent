---
name: vsti-drums-routing
description: Expert VSTi routing (Kontakt 8, Addictive Drums 2, samplers), realistic drum programming & drum maps, and Audio-to-MIDI stem transcription via transcribe_stem and apply_stage_midi. Load whenever working with drums, Kontakt/AD2/VSTi routing, or stem transcription.
---

# VSTi Routing, Drum Programming & Stem-to-MIDI in REAPER

## 0. Instrument Priority: Real VSTis First (NO `ReaSynth` / `ReaSynDr` by Default!)
- **NEVER** add `ReaSynth` or `ReaSynDr` when real VSTis (like **Kontakt 8** or **Addictive Drums 2**) are already in the project or installed on the system, unless the user explicitly asks for REAPER stock synths.
- **Installed Native Instruments on this PC:**
  - **Kontakt 8 Libraries:** `Cloud Supply` (atmospheric/melancholic pads, keys, plucks, leads), `Bouquet` (warm/dreamy keys & synths), `Butch Vig Drums` (punchy modern/rock/electronic drums), `80s New Wave` (retro synths/loops), `Bump` (grooves/beats).
  - **NI Effects (can be loaded directly via `fx_add`):** `Guitar Rig 7`, `Bite` (bitcrusher/lo-fi).
- **How to load Kontakt 8 instruments:**
  1. If a matching Kontakt 8 / VSTi track already exists in `get_state_snapshot`, route staged MIDI to it via `route_to_track_guid`.
  2. If the user has saved REAPER FX Chains (e.g. `Cloud Supply.RfxChain`, `Butch Vig Drums.RfxChain`) in REAPER's `FXChains` folder, `fx_add` with `"<Name>.RfxChain"` loads Kontakt 8 with that exact preset pre-loaded!
  3. Otherwise, add `Kontakt 8` via `fx_add` (or create the `[STAGE]` MIDI tracks cleanly) and tell the user in 1 friendly sentence which of their installed Kontakt libraries (e.g. *Cloud Supply* for pads, *Butch Vig Drums* for drums) to click inside Kontakt 8 — **do NOT silently replace it with `ReaSynth`**.

## 1. Non-Destructive VSTi Staging (`apply_stage_midi`)
- Never overwrite a musician's main MIDI arrangement directly.
- Always stage new or transcribed MIDI onto a `[STAGE] <Name>` track and pass `route_to_track_guid=<target_vsti_track_guid>`.
- The bridge automatically creates a **MIDI-only Send** (`I_SRCCHAN=-1, I_MIDIFLAGS=0`) into the target VSTi track (Kontakt 8, Addictive Drums 2, Omnisphere, etc.), so the staged part is immediately audible through the user's exact instrument and FX chain while staying 1-click commit/rollback safe.

## 1b. Critical Kontakt 8 Key-Range & Octave Rules (Verified from Official Manuals!)
- **1-Octave Naming Offset:** Kontakt uses **`C3 = MIDI 60`** (Yamaha convention), while REAPER/scientific notation uses **`C4 = MIDI 60`**. Therefore:
  - Kontakt `C0` = **`MIDI 24`** | Kontakt `C1` = **`MIDI 36`** | Kontakt `C2` = **`MIDI 48`** | Kontakt `C3` = **`MIDI 60`**!
- **Verify Every Kontakt Track Produces Audio:** After staging MIDI onto a Kontakt track, run a quick `analyze_audio(render_mode="track_post_fx", track_guid=...)` over an active passage. If `true_peak_dbtp <= -120 dB`, your notes are outside the library's mapped key range or off by 1 octave!
- **Verified Library Keymaps:**
  - **NI Middle East (Pattern Mode — `Middle East Ensemble` / solo instruments):** Lowest red octave = 12 Pattern-Hold keys at Kontakt `C1–B1` = **`MIDI 36–47`** (hold long notes for full grooves!). `CC1` ModWheel controls low-to-high balance or fill speed.
  - **NI Middle East (`Middle East Percussion.nki` — One-Shot Ensemble, 10 instruments by octave, Kontakt `C3 = MIDI 60`):**
    - `Davul` (deep bass war drum): Kontakt `C-1–B-1` = **`MIDI 12–23`**
    - `Dohola` (deep goblet drum): Kontakt `C0–B0` = **`MIDI 24–35`**
    - `Doumbek` (Egyptian goblet): Kontakt `C1–B1` = **`MIDI 36–47`**
    - `Darbuka` (crisp Turkish goblet): Kontakt `C2–B2` = **`MIDI 48–59`**
    - `Tombak` (wooden Persian goblet): Kontakt `C3–B3` = **`MIDI 60–71`**
    - `Bendir` (large frame drum): Kontakt `C4–B4` = **`MIDI 72–83`**
    - `Riq` (tambourine w/ jingles): Kontakt `C5–B5` = **`MIDI 84–95`**
    - `Duff` (deep frame drum): Kontakt `C6–B6` = **`MIDI 96–107`**
    - `Daf` (Persian frame drum w/ jingles): Kontakt `C7–B7` = **`MIDI 108–119`**
    - `Zil` (finger cymbals): Kontakt `C8–F8` = **`MIDI 120–125`**
    *(Within each octave, lowest keys `C`/`D` = deep Dum/open hits, `E`/`F` = sharp Tek/Ka/rim hits.)*
  - **Evolution Series — World Colors Clar-Duduk:**
    - Playable blue key range: Kontakt `F#2–B3` = **`MIDI 54–71`** (notes outside `54–71` are silent!).
    - Left-hand Keyswitch slots (9 active cyan/yellow keys): Kontakt `C0–G#0` = **`MIDI 24–32`** (Slot 1 `MIDI 24`: `vel 0–80` Sustained Soft Vibrato, `vel 81–109` Swell Short, `vel 110–127` Swell Short Vibrato).
    - **Avoid swallowed rapid notes:** `Swell Short` (`vel 81–127`) has a slow swell attack (`~300 ms`), so rapid `< 150 ms` notes get swallowed! Use `vel 65–78` (`Sustained`) + `CC11` Expression for melodies (`≥ 250 ms`/note) and write **trills as ONE held sustained note + rapid `pitch_bends`** (`8192 ↔ 12288` at `8–12 Hz`); reserve `vel 115–125` only for long `2–3 s` standalone swells.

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
