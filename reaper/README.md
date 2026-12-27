# REAPER-Skripte einrichten (Phase 1)

Beide Skripte nutzen nur die eingebaute ReaScript-API (kein SWS nötig).

## 1. Skripte in der Action List registrieren

1. REAPER öffnen → **`Actions` → `Show action list...`** (`?`).
2. Unten bei *ReaScript* auf **`Load ReaScript...`** klicken.
3. Beide Dateien aus `c:\Users\miron\reaper-agent\reaper\` laden:
   - `agent_worker.lua` (dauerhafter Background-Worker mit Toggle-Status)
   - `ai_rollback.lua` (1-Klick-Rollback für den letzten `[AI:<turn_id>]`-Turn)

## 2. Als Toolbar-Buttons anlegen (empfohlen)

1. Rechtsklick auf die Haupt-Toolbar → **`Customize toolbar...`**.
2. **`Add...`** → `Script: agent_worker.lua` auswählen (leuchtet aktiv, solange der Worker läuft).
3. **`Add...`** → `Script: ai_rollback.lua` auswählen.
4. **`Save`** klicken.

## 3. Worker starten & Phase 1 prüfen

1. Toolbar-Button für **`agent_worker.lua`** anklicken → in der Konsole erscheint:
   `[REAPER-AI] Worker started (watching ipc/inbox/).`
   (Beim erneuten Klick auf *Terminate instances* bestätigen, damit `atexit` den Button zurücksetzt.)
2. Im Terminal aus `c:\Users\miron\reaper-agent` ausführen:

```powershell
python scripts/verify_reaper_phase1.py
```

3. Danach in REAPER den Button **`ai_rollback.lua`** klicken → die Test-Spur **`ÄÖÜ Test-Spur ß`** wird per 1-Klick-Undo entfernt.
