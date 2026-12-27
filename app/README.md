# REAPER KI-Assistent (Native Sidebar & Web-Fallback)

Für Nicht-Techniker gibt es eine **native, andockbare Sidebar direkt in REAPER** ([`reaper/ai_sidebar.lua`](../reaper/ai_sidebar.lua) via **ReaImGui**), die im Hintergrund dein **OpenCode-Go-Abo** (`opencode run` + [`opencode.json`](../opencode.json)) nutzt – ohne Browser und ohne Terminal.

## 1-Klick-Einrichtung (auf deinem PC & später auf Dads PC)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_for_dad.ps1
```

Das Skript erledigt automatisch:
1. Installiert **ReaPack** (`reaper_reapack-x64.dll`) und **ReaImGui** (`reaper_imgui-x64.dll`) direkt nach `%APPDATA%\REAPER\UserPlugins\`.
2. Erstellt bei Bedarf `bridge/.venv` und `ml/.venv`.
3. Schreibt [`opencode.json`](../opencode.json) automatisch mit den Pfaden des jeweiligen PCs.
4. Trägt `agent_worker.lua` + `ai_sidebar.lua` in `%APPDATA%\REAPER\Scripts\__startup.lua` ein.

Danach einmalig **OpenCode CLI** installieren & mit **OpenCode Go** anmelden, REAPER neu starten, und die **KI-Assistent**-Sidebar per Drag/Rechtsklick an den rechten Rand andocken – REAPER merkt sich das dauerhaft.

## Optionaler Web-UI-Fallback (falls ohne ReaImGui)

```powershell
bridge\.venv\Scripts\python.exe app\web_harness.py --open
```
