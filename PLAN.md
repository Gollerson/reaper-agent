# Projektplan: Automatisierte REAPER- & Stem-to-MIDI-Pipeline

Ziel: Ein deterministisches, transaktionssicheres **lokales** Setup, bei dem ein austauschbarer lokaler MCP-Client (z. B. OpenCode CLI, Claude Desktop oder ein eigenes Headless-Skript) über eine schlanke `stdio`-MCP-Bridge mit REAPER interagiert – inklusive atomarem Undo-Safety-Net, lautheitsnormiertem A/B-Audio-Feedback und lokalem Stem-to-MIDI-Routing auf der RTX 4070 Super (**YourMT3+-First**).

### Festgelegte Design-Entscheidungen

- **Staging-Workflow (Default):** Separates `[STAGE] <Name>`-Track mit automatischem **MIDI-Only-Send** (`I_SRCCHAN = -1`, `I_MIDIFLAGS = 0`) an die bestehende Instrumenten-Spur (Kontakt 8 / Addictive Drums 2). So ist gestagtes MIDI sofort hörbar, ohne schwere VSTi-Instanzen doppelt zu laden.
- **MCP-Scope:** Lokale Einzelrechner-Bridge (`stdio`) mit allen **5** Primitiven direkt für den Agent erreichbar (`get_state_snapshot`, `apply_param_patch`, `apply_stage_midi`, `analyze_audio`, `transcribe_stem`).
- **Stem-to-MIDI-Backend:** **YourMT3+** als einheitliches Default-Modell für alle Instrument-Typen (ein PyTorch-Environment für Piano, Poly/Multi, Drums und melodische Stems inkl. AD2-/GM-Drum-Mapping). Spezialmodelle bleiben über dasselbe Router-Interface als optionale Phase 4b vorgesehen.

---

## 1. System-Architektur & Verzeichnisstruktur

```text
[Lokaler MCP-Client: OpenCode / Claude Desktop / Headless-Skript]
        │  MCP (stdio) — niemals Logs/Prints auf stdout!
        ▼
[bridge/server.py (Core-Venv, <0.5 s Startzeit, Logs → stderr / logs/)]
        │
        ├──(Atomic JSON-IPC: *.tmp → os.replace)──▶ [reaper/agent_worker.lua]
        │     inbox/  ·  outbox/  ·  deadletter/      (+ lib/json.lua, ai_rollback.lua)
        │     heartbeat.json (ca. alle 1–2 s)                 │
        │                                                      ▼
        ├── bridge/analyze_audio.py (CPU, Core-Venv)   [REAPER Projekt (.rpp)]
        │                                               (Kontakt 8, AD2, FX)
        └── ml/transcribe_stem.py (Subprozess/Worker)
              (Isolierte GPU-Venv, RTX 4070 Super)
```

### Verzeichnisstruktur

```text
reaper-agent/
├── PLAN.md
├── .gitignore                  # Ignoriert renders/, logs/, backups/, ipc/*, venvs, weights
├── bridge/                     # Schlanke Core-Venv (schneller stdio-Start)
│   ├── server.py               # MCP-Server (stdio) mit 5 festen Primitiven
│   ├── ipc_client.py           # Atomic-Write-IPC, Heartbeat-/TTL-Check, Timeouts
│   └── analyze_audio.py        # Lautheitsnormierte A/B-Diff-Analyse (CPU)
├── ml/                         # Isolierte PyTorch/CUDA-Venv (RTX 4070 Super)
│   ├── transcribe_stem.py      # YourMT3+-First Stem-to-MIDI + Groove-Lock-Cleanup
│   ├── drum_maps.py            # Mapping: Standard/GM ↔ AD2 XLN MIDI Map
│   └── setup_models.py         # Vorab-Download & Verifikation der Modell-Weights
├── reaper/
│   ├── agent_worker.lua        # Dauerhaftes defer()-Skript (EnumerateFiles, Toggle-Button)
│   ├── ai_rollback.lua         # 1-Klick-Rollback für den letzten [AI:<turn_id>]-Turn
│   └── lib/
│       └── json.lua            # Gebündelter Pure-Lua-JSON-Parser (z. B. rxi/json / dkjson)
├── ipc/                        # Laufzeit-IPC (in .gitignore)
│   ├── inbox/                  # Job-JSONs von Python → REAPER
│   ├── outbox/                 # Ergebnisse / Fehler / Stacktraces von REAPER → Python
│   ├── deadletter/             # Abgelaufene (TTL) oder ungültige Jobs
│   └── heartbeat.json          # Worker-Timestamp + aktiver project_path
├── renders/                    # Temporäre WAV-Exports (in .gitignore)
├── logs/                       # Bridge- & ML-Logs (in .gitignore)
└── backups/                    # Optionale Crash-.rpp-Kopien (in .gitignore)
```

> [!IMPORTANT]
> **Windows-Pfad & Git-Trennung:**
> - Das Bridge-Repo bewusst auf einem reinen **ASCII-Pfad** ablegen (`c:\Users\miron\reaper-agent`), um bekannte UTF-8-/Umlaut-Probleme bei `io.open` in Windows-Lua zu vermeiden.
> - **Musikprojekte (`.rpp`) nicht in dieses Git-Repo legen:** `.rpp`-Dateien enthalten riesige Base64-Plugin-Chunks (Kontakt 8 / AD2 oft mehrere MB pro Instanz). Hier werden nur Code, Mappings und `PLAN.md` versioniert.

---

## 2. Sicherheits-, IPC- & Transaktions-Konzept

### Atomare Undo-Transaktionen als Hook (nicht als LLM-Tool)

- Vor jedem schreibenden Job öffnet der Lua-Worker automatisch `reaper.Undo_BeginBlock2(0)`.
- Die eigentliche Mutation läuft in `pcall()`.
- **Erfolg:** `reaper.Undo_EndBlock2(0, "[AI:<turn_id>] <desc>", -1)`.
- **Fehler in `pcall()`:** Den Block sauber mit `Undo_EndBlock2(...)` schließen **und sofort `reaper.Undo_DoUndo2(0)` ausführen**, damit partielle Mutationen (z. B. Parameter 1–3 gesetzt, Fehler bei Parameter 4) atomar zurückgerollt werden (*all-or-nothing*).

### Primärer Rollback über REAPER-Undo statt `.rpp`-Reload

- **Schnell & verlustfrei:** Ein Rollback über REAPERs natives Undo dauert Millisekunden und vermeidet 15–60 s Sample-Reload von Kontakt 8 / AD2.
- **Crash-Backups (`.rpp`) nur ergänzend:** Nur erstellen, wenn `project_path ~= ""` (sonst droht bei ungespeicherten Projekten ein modaler „Speichern unter“-Dialog, der `defer()` blockiert). Niemals still `reaper.Main_SaveProject()` über ungesicherte manuelle Edits ausführen; stattdessen `is_dirty` im Snapshot melden und bei Bedarf eine Dateikopie sichern.

### REAPER Toolbar UI (Human-in-the-Loop)

- **Worker-Toggle-Button:** `agent_worker.lua` setzt seinen Status per `SetToggleCommandState()` + `RefreshToolbar2()`, sodass in der REAPER-Toolbar jederzeit sichtbar ist, ob die Bridge aktiv läuft.
- **1-Klick-Rollback-Button (`reaper/ai_rollback.lua`):** Rollt über `Undo_CanUndo2()` / `Undo_DoUndo2()` gezielt alle aufeinanderfolgenden Undo-Blöcke mit dem Präfix `[AI:<last_turn_id>]` zurück. Das LLM ruft keinen Rollback selbst auf.

### Hörbares Non-Destructive Staging (Default)

- Neues oder bereinigtes MIDI landet standardmäßig auf einer separaten Spur `[STAGE] <Name>` – niemals destruktiv über bestehende Haupt-Spuren.
- Wenn `route_to_track_guid` angegeben ist, legt `apply_stage_midi` automatisch einen **MIDI-Only-Send** (`I_SRCCHAN = -1`, `I_MIDIFLAGS = 0`) zur Zielspur (z. B. Kontakt 8 oder AD2) an. So ist das Ergebnis sofort hörbar, ohne eine zweite VSTi-Instanz zu laden.

### Gehärtete Windows File-IPC

- **Atomic Writes (beide Richtungen):** Immer erst `*.tmp` schreiben und flushen, dann atomar per `os.replace()` (Python) bzw. `os.rename()` (Lua) auf `*.json` umbenennen. Verhindert Partial Reads und File-Locking-Konflikte beim ~30-Hz-Polling.
- **Kein `io.popen()`:** Polling ausschließlich über `reaper.EnumerateFiles()` (kein Fenster-Flackern, keine GUI-Blockade unter Windows).
- **Bundled JSON:** REAPER bringt keinen eigenen JSON-Parser mit → `reaper/lib/json.lua` liegt direkt im Repo.
- **Heartbeat-Monitoring:** `agent_worker.lua` aktualisiert `ipc/heartbeat.json` ca. alle 1–2 s mit Timestamp und aktivem `project_path`. Die Python-Bridge meldet sofort klar *„REAPER Worker nicht aktiv“*, statt bis zum Timeout zu hängen.
- **Job-TTL & Project-Binding:**
  - Jeder Job trägt `created_at` (TTL z. B. 60 s). Abgelaufene Jobs verschiebt der Worker nach `ipc/deadletter/`, sodass liegengebliebene Jobs nach einem Neustart nie verspätet feuern.
  - Mutierende Jobs tragen `expected_project_path`. Weicht das aktuell aktive REAPER-Projekt ab (z. B. Tab-Wechsel), bricht der Worker sauber mit `PROJECT_MISMATCH` ab.
- **Sauberes `stdio`:** In `bridge/server.py` (und allen importierten Modulen) darf nichts auf `stdout` geschrieben werden – Warnings, Debug-Logs und ML-Ausgaben gehen strikt nach `stderr` oder in `logs/`.

---

## 3. Die 5 lokalen MCP-Primitiven (Thin Bridge)

### 1. `get_state_snapshot` (Read-Only, 2-stufig / gescopt)

Verhindert Token-Explosion durch Plugins mit 512–2048+ Host-Parametern (Kontakt 8, AD2) und liefert direkt Studio-Kontext.

- **Default-Modus (schlankes Projekt-Skelett):**
  - Projekt-Metadaten: `project_path`, `is_dirty`, `bpm`, `time_sig`, Tempo-Map-Marker.
  - **REAPER-UI-Kontext:** `selected_tracks`, `selected_items` (inkl. Quell-WAV-Pfad, Start-/Endzeit), `time_selection`, `edit_cursor_sec`.
  - Tracks: `track_guid`, Index, Name, Mute/Solo, Volume/Pan, Sends.
  - FX-Übersicht pro Track: Name, `fx_guid`, `enabled`, `wet` (ohne ungefilterte Parameter-Dumps).
- **Detail-Modus (gezielt gefiltert):**
  - Filter-Parameter: `track_guids`, `fx_guids`, `param_query`.
  - Liefert pro Parameter sowohl `value_norm` (`0.0–1.0`) als auch **`display_value`** (via `TrackFX_GetFormattedParamValue`, z. B. `"-3.2 dB"`, `"4.8 kHz"`).
  - Leere Dummy-Slots (z. B. `#000`, `#001`, …) werden automatisch herausgefiltert.
- **Scoped `state_hash`:** Bezieht sich nur auf die relevanten Track-/FX-Daten, nicht auf Cursor- oder Selektionswechsel.

### 2. `apply_param_patch` (Transaktional, GUID-basiert)

- **Adressierung über stabile REAPER-GUIDs** (keine anfälligen Track-Namen oder sich verschiebenden Indizes).
- **Unterstützte Target-Typen:**
  - `fx_param` (FX-Parameter via `track_guid` + `fx_guid` + Parameter-Index/-Name)
  - `fx_meta` (`enabled`/Bypass, `wet`/Dry)
  - `track_param` (`volume`, `pan`, `mute`, `solo`)
  - `send_param` (`volume`, `mute`)
- **Optimistic Locking mit Float-Toleranz:** `abs(current - before_norm) < 1e-4` statt exaktem `==`, damit VST3-Rundung (`0.65` → `0.649999976`) keine Fehlalarme auslöst.
- **Readback-Verifikation:** Gibt für jeden geänderten Parameter `actual_norm` + `actual_display` nach dem Schreiben zurück.
- Läuft vollständig in einem atomaren `[AI:<turn_id>]`-Undo-Block (Rollback bei erstem Fehler).

### 3. `apply_stage_midi` (Non-Destructive, Popup-frei)

- **Kein `InsertMedia()`:** Vermeidet modale Import-Dialoge („Tempo-Map importieren? / Mehrspurig expandieren?“).
- Schreibt Noten + CCs (`CC1`, `CC11`, `CC64`) deterministisch über `reaper.CreateNewMIDIItemInProj()` + `MIDI_GetPPQPosFromProjTime()` + `MIDI_SetAllEvts()` – exakt an `start_sec` und REAPERs Tempo-Map ausgerichtet.
- Legt `[STAGE] <Name>` an (oder aktualisiert es) und erstellt bei `route_to_track_guid` automatisch den **MIDI-Only-Send** (`I_SRCCHAN = -1`, `I_MIDIFLAGS = 0`) an die Ziel-Instrumentenspur.

### 4. `analyze_audio` (Read-Only, Non-Destructive Render + A/B-Diff)

- Rendert die aktuelle Time Selection (oder explizites `start_sec`/`end_sec`, gedeckelt z. B. auf 30 s) für `master` oder eine Zielspur (`pre_fx` vs. `post_fx` bzw. Diff gegen einen vorherigen Render) über Action **`42230`** (*Render project, using the most recent render settings, auto-close render dialog*).
- **Vollständige Zustands-Wiederherstellung:** Sichert alle betroffenen `RENDER_*`-Projekt-Einstellungen, Time Selection sowie temporäre Bypass-/Solo-Zustände und stellt sie in einem garantierten `pcall`-Cleanup-Block wieder her.
- **Kompaktes A/B-Diff-JSON:**
  - **Lautheit & Pegel:** Integrated LUFS, RMS-Delta, **True Peak (dBTP)**, Clipping-Overs.
  - **Lautheitsnormiertes Spektrum:** Band-Energien (Sub, Low-Mid, Mid, Presence, Sibilanz 5–9 kHz, Air) auf identische RMS/LUFS normalisiert, damit Makeup-Gain den Klangvergleich nicht verfälscht.
  - **Dynamik:** Crest-Factor, Peak-to-RMS, EBU-R128 Short-Term **LRA** (über `ffmpeg ebur128` bzw. Kurzzeit-Perzentile – nicht allein `pyloudnorm`, da `pyloudnorm` keine LRA berechnet), Noise-Floor in Pausen.
  - **Zeit & Stereo:** Tail-to-Body-Ratio nach Wortenden/Transienten, Mid/Side-Verhältnis **+ Phase-Correlation (`-1..+1`)**.
  - **Validitäts-/Konfidenz-Flags:** Liefert `null` (statt Scheinwerten), wenn ein Clip z. B. zu kurz für LRA ist oder keine echten Pausen für Noise-Floor enthält.

### 5. `transcribe_stem` (Lokal, GPU: GTX 1060 `sm_61` & RTX 4070 Super)

- Ruft `ml/transcribe_stem.py` in der isolierten GPU-Venv auf (Subprozess mit Live-Progress-Streaming).
- **Hardware-Profile:** Unterstützt sowohl **GTX 1060 (Pascal `sm_61`, 3–6 GB VRAM, `torch==2.6.0+cu124`, `fp32`, `batch_size=1..2`, `YMT3+`)** als auch **RTX 4070 Super (`sm_89`, 12 GB VRAM, `bf16`, `batch_size=8`, `YPTF.MoE`)**. *(Wichtig: `cu128+` hat `sm_61` entfernt.)*
- **Parameter:** `audio_path` oder `item_guid`, optional `start_sec`/`end_sec` (Default: Item-Grenzen), `instrument_type` (`piano` | `monophonic_lead` | `poly_multi` | `drums`), `drum_map` (`ad2` | `gm`), `groove_strength` (`0.0–1.0`), `max_shift_ms` (Default: `25`), `backend` (Default: `yourmt3`).
- Liefert Pfad zur bereinigten `.mid` (`midi_path`), strukturierte Note-/CC-Events, `recommended_stage_args` für `apply_stage_midi` sowie kompakte Cleanup-/Groove-Lock-Metriken.

---

## 4. Stem-to-MIDI-Pipeline (`ml/transcribe_stem.py`) – YourMT3+-First

### Einheitliches Default-Backend (Phase 4a)

Zum Start wird **YourMT3+** lokal auf der **RTX 4070 Super (12 GB VRAM)** als zentrales Default-Modell für **alle** Instrument-Typen (`piano`, `monophonic_lead`, `poly_multi`, `drums`) genutzt. Vorteil: nur **eine** PyTorch/CUDA-Venv, schneller Aufbau, einheitliches Ausgabeformat und direktes **AD2 XLN MIDI Map** / GM-Mapping über `ml/drum_maps.py`.

### Optionale Spezialisten-Upgrades (Phase 4b – über dasselbe Router-Interface)

Erst zuschalten, wenn reale Tests zeigen, dass YourMT3+ bei einem konkreten Instrument-Typ abfällt:

| `instrument_type` / Stufe | Optionales Spezialmodell | Grund für Upgrade |
| :--- | :--- | :--- |
| `piano` | **ByteDance `piano_transcription_inference`** | Feineres Velocity-Tracking und explizites Sustain-Pedal (`CC64`) |
| `monophonic_lead` | **`FCPE`** oder **`RMVPE`** | Kontinuierliche `f0`- & Energie-Kurve → Noten-Segmentierung mit Hysterese + gethinnte `CC1`/`CC11`-Expression |
| `drums` | **`DrumSep`** (RoFormer/Demucs Sub-Stems) + Onset-/Velocity-Detektor | Ersetzt veraltetes `ADTLib` (TF1/`madmom`-Probleme unter aktuellem Python/Windows); saubere Kick/Snare/HiHat/Toms/Cymbals-Trennung |
| Optionaler Pre-Filter | **UVR / RoFormer** (De-Reverb / De-Noise) | Vor der Transkription bei stark verhallten Stems; explizites `del model; gc.collect(); torch.cuda.empty_cache()` zwischen den Stufen (12 GB VRAM) |

### Deterministische Nachbearbeitung in Python

1. **REAPER-Tempo-Map als Basis:** Übernimmt BPM, Taktart und Tempo-Marker aus `get_state_snapshot`, statt blindes Audio-Beat-Tracking (vermeidet Half-/Double-Time-Fehler).
2. **Optionaler Groove-Lock:** Richtet Onsets weich an einer Referenzspur (z. B. AD2-Drum-MIDI oder Kick/Snare-Audio) aus – gesteuert über `groove_strength` (`0.0–1.0`) und einen harten **`max_shift_ms`-Clamp** (Default: `25 ms`), damit Synkopen und Grace-Notes nicht aufs falsche 16tel springen.
3. **Deterministisches Cleanup:** Geister-Noten / Micro-Onsets unter Schwellenwert filtern, Noten-Overlaps bereinigen, redundante CC-Events ausdünnen (CC-Thinning) und bei Drums über `ml/drum_maps.py` auf `ad2` (XLN) oder `gm` mappen.

### Environment-Trennung

- **Core-Venv (`bridge/`):** Minimalistisch (MCP-SDK, `numpy`, `scipy`, `librosa`, `soundfile`, `pyloudnorm`, etc.) – garantiert schnellen `stdio`-Start (<0,5 s).
- **ML-Venv (`ml/`):** Isoliertes PyTorch + CUDA + YourMT3+ (+ später optionale Spezialisten).
- **`ml/setup_models.py`:** Lädt und verifiziert alle Modell-Weights vorab – niemals während eines laufenden MCP-Tool-Calls.

---

## 5. Umsetzungs-Phasen

### Phase 1 – IPC-Fundament & Sicherheitsnetz
- [x] Repo-Struktur unter `c:\Users\miron\reaper-agent` inkl. `.gitignore` und Git-Init anlegen (keine `.rpp`-Projekte im Repo).
- [x] `reaper/lib/json.lua` bundlen.
- [x] `reaper/agent_worker.lua` implementieren: `defer()`-Loop mit `reaper.EnumerateFiles()`, Atomic Writes (`*.tmp` → `*.json`), Heartbeat (`ipc/heartbeat.json`), Job-TTL (`ipc/deadletter/`), `expected_project_path`-Guard und Toolbar-Toggle (`SetToggleCommandState` + `RefreshToolbar2`).
- [x] Atomare Undo-Transaktion (`Undo_BeginBlock2` / `pcall()` / `Undo_EndBlock2` + sofortiges `Undo_DoUndo2(0)` bei Fehler) und Stacktrace-Rückgabe in `ipc/outbox/`.
- [x] `reaper/ai_rollback.lua` für 1-Klick-Revert des letzten `[AI:<turn_id>]`-Turns implementieren.
- [x] Verifizieren: erfolgreicher Test-Job, bewusster Fehler-Job (muss atomar zurückrollen), Rollback-Button und Umlaut-/UTF-8-Spurnamen. *(Automatische Live-Checks gegen REAPER `7.86/x64` bestanden; 1-Klick-Rollback-Button in REAPER noch manuell klicken.)*

### Phase 2 – Core-Venv & MCP-Bridge
- [x] Schlanke Core-Venv anlegen (`<0,5 s` Startzeit, strikt kein Output auf `stdout`).
- [x] `bridge/ipc_client.py` (Atomic Writes, Heartbeat-Prüfung, Timeout-Handling) und `bridge/server.py` (`stdio`-MCP-Server) aufsetzen.
- [x] Primitiven 1–3 umsetzen:
  - `get_state_snapshot` (2-stufig + UI-Kontext + `display_value` + `#000`-Filter + scoped `state_hash`)
  - `apply_param_patch` (GUID-basiert, `fx_param`/`fx_meta`/`track_param`/`send_param`, Epsilon `1e-4`, Readback)
  - `apply_stage_midi` (`MIDI_SetAllEvts`, Popup-frei, `[STAGE] <Name>` + MIDI-Only-Send)
- [ ] Server im lokalen MCP-Client registrieren und End-to-End testen.

### Phase 3 – Audio-Analyse & Bake-Loop
- [x] `bridge/analyze_audio.py` implementieren: lautheitsnormiertes Spektrum, RMS/LUFS-Delta, True Peak (dBTP), Clipping-Overs, Crest-Factor, Short-Term-LRA (`ffmpeg ebur128` oder Perzentile), Noise-Floor, Tail-to-Body, M/S + Phase-Correlation sowie Validitäts-/Konfidenz-Flags.
- [x] Non-Destructive Render-Hook in Lua bauen (Action `42230`, komplettes Sichern & Wiederherstellen von `RENDER_*`, Time Selection und Bypass/Solo im `pcall`-Cleanup).
- [x] A/B-Diff-Loop auf einer kurzen Time Selection Ende-zu-Ende testen. *(Non-destruktiver Render via Action `42230` & `analyze_audio` live gegen REAPER `7.86/x64` bestanden.)*

### Phase 4a – Stem-to-MIDI (YourMT3+-First)
- [x] Isolierte ML-Venv (`ml/.venv`) inkl. `cu124`-Pin (`torch==2.6.0` für GTX 1060 `sm_61` + RTX 4070 Super) und Hardware-Profil-Auswahl (`ml/device_utils.py`) einrichten.
- [x] `ml/setup_models.py` (Hardware-Check + Installer für `cu124` PyTorch, `mimbres/YourMT3` & Checkpoints) erstellen.
- [x] `ml/drum_maps.py` (GM ↔ AD2 XLN MIDI Map), `ml/postprocess.py` (Tempo-Map-Anker, Groove-Lock mit `groove_strength` & `max_shift_ms`-Clamp, Cleanup, CC-Thinning) und `ml/transcribe_stem.py` (`yourmt3` default + `test_onset` Test-Backend) implementieren.
- [x] `transcribe_stem` als 5. MCP-Tool in `bridge/server.py` verdrahten (Item-GUID-Auflösung + Tempo-Map + Live-Progress-Notifications).
- [ ] `ml/setup_models.py --install-torch --model ymt3_plus` auf Ziel-GPU ausführen und gegen Kontakt 8 / AD2 testen.

### Phase 4b – Optional: Spezialmodell-Upgrades
- [ ] Nach Praxistests gezielt über dasselbe Router-Interface nachrüsten, wo YourMT3+ schwächelt: ByteDance `piano_transcription_inference` (`CC64`), `FCPE`/`RMVPE` (`CC1`/`CC11` mit Hysterese & CC-Thinning), `DrumSep` + Onset-Detektor (statt `ADTLib`) oder UVR/RoFormer Pre-Filter mit VRAM-Cleanup.

### Phase 5 – Optional: Sandboxed `execute_reascript`
- [ ] Erst ergänzen, wenn Batch-Editing (Slicing/Routing vieler Items) mit den 5 Primitiven zu umständlich wird.
- [ ] Strikte Sandbox: nicht nur `os`, `io`, `debug` entfernen, sondern explizites **Allowlist-/Blocklist-Proxy auf `reaper.*`** (blockiert u. a. `ExecProcess`, `CF_ShellExecute`, `Main_openProject`, `Main_SaveProject`, `Exit`), ausgeführt im atomaren `[AI:<turn_id>]`-Undo-Korsett.
