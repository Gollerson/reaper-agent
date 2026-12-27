# MCP-Bridge einbinden (Phase 2)

Die Core-Venv liegt isoliert unter `bridge/.venv` (nur `mcp`, schneller `stdio`-Start, keine Logs auf `stdout`).

## Voraussetzung

In REAPER muss `Script: agent_worker.lua` laufen (siehe [`reaper/README.md`](../reaper/README.md)).

## Registrierung in OpenCode

In deiner OpenCode-Konfiguration (`opencode.json`):

```json
{
  "mcp": {
    "reaper-agent": {
      "type": "local",
      "command": [
        "c:/Users/miron/reaper-agent/bridge/.venv/Scripts/python.exe",
        "-m",
        "bridge.server"
      ],
      "environment": {
        "REAPER_AGENT_ROOT": "c:/Users/miron/reaper-agent"
      },
      "enabled": true
    }
  }
}
```

## Registrierung in Claude Desktop

In `%APPDATA%\Claude\claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "reaper-agent": {
      "command": "c:/Users/miron/reaper-agent/bridge/.venv/Scripts/python.exe",
      "args": ["-m", "bridge.server"],
      "env": {
        "REAPER_AGENT_ROOT": "c:/Users/miron/reaper-agent"
      }
    }
  }
}
```

## Verfügbare Tools (alle 5 MCP-Primitiven)

- **`get_state_snapshot`** – Schlankes Projekt-Skelett inkl. UI-Kontext; optional per `track_guids` / `fx_guids` / `param_query` gefilterte FX-Parameter (`value_norm` + `display_value`, ohne `#000`-Dummy-Slots).
- **`apply_param_patch`** – Atomarer GUID-basierter Patch (`fx_param`, `fx_meta`, `track_param`, `send_param`) mit Optimistic Locking (`epsilon = 1e-4`) und Readback.
- **`apply_stage_midi`** – Popup-freies MIDI-Staging auf `[STAGE] <Name>` inkl. optionalem MIDI-Only-Send (`I_SRCCHAN = -1`, `I_MIDIFLAGS = 0`) an Kontakt 8 / AD2.
- **`analyze_audio`** – Non-destruktiver Render via Action `42230` (stellt alle `RENDER_*`-Settings, Selektion und FX-Bypass-Zustände wieder her) bzw. Offline-WAV-Analyse mit LUFS, True Peak (dBTP), lautheitsnormiertem Spektrum, Short-Term-LRA, Noise-Floor, Tail-to-Body, M/S + Phase-Correlation und A/B-Diff (`track_ab` oder `compare_to_render_id`).
- **`transcribe_stem`** – Lokale GPU-Transkription (**YourMT3+-First**, GTX 1060 `sm_61` + RTX 4070 Super kompatibel) in der isolierten `ml/.venv` inkl. Tempo-Map-Anker, Groove-Lock-Clamp, Cleanup, AD2/GM-Drum-Map und MCP-Progress-Notifications.

## Live-Tests (Phase 2–4)

```powershell
bridge\.venv\Scripts\python.exe scripts\verify_reaper_phase2.py
bridge\.venv\Scripts\python.exe scripts\verify_reaper_phase3.py --mode master
bridge\.venv\Scripts\python.exe scripts\verify_reaper_phase3.py --mode track_ab --track-guid "{DEINE-GUID}"
bridge\.venv\Scripts\python.exe scripts\verify_reaper_phase4.py
```

Logs landen in `logs/bridge.log` (nie auf `stdout`).
