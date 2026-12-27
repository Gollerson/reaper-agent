---
name: mixing-audio
description: Expert audio mixing, gain staging, EQ, compression, loudness, stereo imaging, and iterative A/B verification in REAPER using analyze_audio, get_state_snapshot, and apply_param_patch. Load whenever mixing, balancing, polishing, or diagnosing audio quality.
---

# Audio Mixing & Objective A/B Analysis in REAPER

## 1. Iterative Measure–Adjust–Verify Loop
- Use `analyze_audio` as your ears — both before making decisions and for intermediate verification after key adjustments.
- **Keep renders fast during iteration:** Analyze a representative `8–16 s` section (e.g. the loudest chorus or problem passage) during intermediate checks. Only render longer sections for a final full-mix verification.
- Use `render_mode="track_ab"` on individual tracks to compare `pre_fx` vs `post_fx` with loudness-matched spectral and dynamic diffs — this proves whether your FX chain actually improved the sound rather than just making it louder.

## 2. Gain Staging & Headroom Targets
- **Master bus targets:** Integrated loudness around `-14` to `-16 LUFS` (clean headroom for further work), True Peak `≤ -1.5 dBTP`, and strictly `0` clipping overs (`clipping_overs == 0`).
- **Track staging:** Keep individual instrument tracks peaking comfortably around `-10` to `-18 dB` before master summing. Fix clipping at the source track first, not by pulling down only the master.

## 3. Interpreting `analyze_audio` Metrics
Always check `validity` flags before drawing conclusions (e.g. `lra_valid` requires ≥ 3 s audio, `noise_floor_valid` requires pauses):
- **Loudness-matched spectral bands (`spectrum_db_loudness_matched`):**
  - `sub` (`20–60 Hz`): foundation; keep focused on kick & sub-bass, mono-centered.
  - `low_mid` (`60–250 Hz`): warmth vs mud (`180–350 Hz` buildup masks clarity).
  - `mid` (`250–2000 Hz`): body and core musicality (`400–600 Hz` can sound boxy).
  - `presence` (`2–5 kHz`): definition and forwardness (`2.5–4 kHz` excess causes ear fatigue/harshness).
  - `sibilance` (`5–9 kHz`): vocal/cymbal crispness vs piercing sibilance.
  - `air` (`9–20 kHz`): sheen and openness.
- **Dynamics:**
  - `crest_factor_db`: healthy musical mixes usually sit around `9–15 dB` (`< 7 dB` = over-compressed/lifeless; `> 18 dB` on dense mixes = untamed transient spikes).
  - `lra_lu`: dynamic contrast across the passage (`4–10 LU` typical for modern pop/electronic, `10–18 LU` for acoustic/cinematic).
- **Space & Phase:**
  - `phase_correlation`: keep well above `+0.3` (ideally `+0.5` to `+0.95`). Values near `0` or negative indicate severe mono cancellation.
  - `tail_to_body_db`: detects excessive reverb wash smearing transients.

## 4. Practical Mixing Priorities
1. **Balance first:** Fix track fader levels and panning before reaching for plugins.
2. **Subtractive EQ before boosts:** High-pass non-bass tracks (`80–120 Hz`), carve mud (`200–350 Hz`) or harsh resonances (`2.5–4 kHz`) with moderate Q, then apply broad, gentle tonal boosts (`+1` to `+3 dB`).
3. **Purposeful compression:** Use slower attack (`20–40 ms`) to preserve punch on drums/plucks; faster attack (`2–10 ms`) to control peaks on vocals/leads. Aim for `2–4 dB` gain reduction per stage unless creative pumping is requested.
4. **Clean space:** Keep reverb/delay `wet` conservative and high-pass reverb tails (`150–300 Hz`) so low-end stays tight.

## 5. Scoped Snapshots & Atomic Patching
- Never fetch all FX parameters across all tracks at once. Query specific tracks/FX with `get_state_snapshot(track_guids=[...], param_query="freq|gain|q|thresh|ratio|atk|rel|wet|dry|mix")`.
- Batch related changes into a single `apply_param_patch` call with a clear `description` and consistent `turn_id` so the musician can undo the entire mixing move in one click.
