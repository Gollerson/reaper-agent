# REAPER KI-Assistent (Oberfläche für Nicht-Techniker)

Einfache deutsche Bedienoberfläche über `http://127.0.0.1:8765`, die im Hintergrund dein **OpenCode-Go-Abo** (`opencode run` + [`opencode.json`](../opencode.json)) und unsere sichere REAPER-Bridge nutzt.

## Was der Nutzer sieht
- **Ampel oben:** `● Verbunden mit REAPER` (grün) / `● Bitte REAPER öffnen` (rot)
- **4 Schnell-Buttons:** Spur als MIDI erkennen · Sound wärmer machen · Schärfe/Zischen mildern · Mix & Lautstärke prüfen
- **Freitextfeld auf Deutsch**
- **Zwei große Sicherheits-Buttons unten:**
  - **Grün (`✓ Übernehmen`)** – macht `[STAGE]`-Spuren dauerhaft
  - **Rot (`↩ Rückgängig`)** – rollt den letzten KI-Turn mit 1 Klick zurück

## Einmalige Einrichtung auf dem Ziel-PC
1. In PowerShell ausführen (richtet REAPER-Autostart ein):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup_for_dad.ps1
   ```
2. **OpenCode CLI** installieren und einmalig mit **OpenCode Go** anmelden.
3. In REAPER einmalig [`reaper/ai_open_assistant.lua`](../reaper/ai_open_assistant.lua) laden und als Toolbar-Button **`KI-Assistent`** ablegen.

## Direktes Starten zum Testen
```powershell
bridge\.venv\Scripts\python.exe app\web_harness.py --open
```
