# 1-Klick-Setup für REAPER KI-Assistent (funktioniert auf deinem PC & auf Dads PC!)
# Richtet ein:
#   1. ReaPack + ReaImGui (x64 DLLs direkt in %APPDATA%\REAPER\UserPlugins\)
#   2. Python Core-Venv (bridge\.venv) & ML-Venv (ml\.venv) falls noch nicht vorhanden
#   3. opencode.json mit dynamischen Pfaden für den aktuellen PC/Benutzer
#   4. REAPER Autostart (__startup.lua) für agent_worker.lua + ai_sidebar.lua
#
# Ausführen:
#   powershell -ExecutionPolicy Bypass -File scripts\setup_for_dad.ps1

param(
    [switch]$SkipDownloads,
    [switch]$SkipVenvs
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoSlash = $RepoRoot -replace "\\", "/"
$WorkerPath = "$RepoSlash/reaper/agent_worker.lua"
$SidebarPath = "$RepoSlash/reaper/ai_sidebar.lua"

Write-Host "=== REAPER KI-Assistent 1-Klick-Setup ===" -ForegroundColor Cyan
Write-Host "Repo-Ordner: $RepoRoot"

$ReaperBase = Join-Path $env:APPDATA "REAPER"
$UserPluginsDir = Join-Path $ReaperBase "UserPlugins"
$ScriptsDir = Join-Path $ReaperBase "Scripts"
New-Item -ItemType Directory -Path $UserPluginsDir -Force | Out-Null
New-Item -ItemType Directory -Path $ScriptsDir -Force | Out-Null

function Install-GitHubDll {
    param(
        [string]$DisplayName,
        [string]$RepoApiUrl,
        [string]$AssetPattern,
        [string]$TargetPath
    )
    if (Test-Path $TargetPath) {
        Write-Host "[OK] $DisplayName bereits installiert ($TargetPath)." -ForegroundColor Green
        return
    }
    if ($SkipDownloads) {
        Write-Host "[SKIP] $DisplayName fehlt, Download übersprungen (-SkipDownloads)." -ForegroundColor Yellow
        return
    }
    Write-Host "[INFO] Lade aktuelle $DisplayName (x64) von GitHub..." -ForegroundColor Cyan
    $Headers = @{ "User-Agent" = "reaper-agent-setup" }
    $Release = Invoke-RestMethod -Uri $RepoApiUrl -Headers $Headers -UseBasicParsing
    $Asset = $Release.assets | Where-Object { $_.name -like $AssetPattern } | Select-Object -First 1
    if (-not $Asset) {
        throw "Kein passendes Asset ($AssetPattern) im Release von $DisplayName gefunden."
    }
    Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $TargetPath -Headers $Headers -UseBasicParsing
    Write-Host "[OK] $DisplayName installiert -> $TargetPath" -ForegroundColor Green
}

# 1. ReaPack + ReaImGui (x64) automatisch installieren
Install-GitHubDll `
    -DisplayName "ReaPack" `
    -RepoApiUrl "https://api.github.com/repos/cfillion/reapack/releases/latest" `
    -AssetPattern "reaper_reapack-x64.dll" `
    -TargetPath (Join-Path $UserPluginsDir "reaper_reapack-x64.dll")

Install-GitHubDll `
    -DisplayName "ReaImGui" `
    -RepoApiUrl "https://api.github.com/repos/cfillion/reaimgui/releases/latest" `
    -AssetPattern "reaper_imgui-x64.dll" `
    -TargetPath (Join-Path $UserPluginsDir "reaper_imgui-x64.dll")

# 2. Python Venvs anlegen (falls auf neuem PC frisch geklont)
if (-not $SkipVenvs) {
    $UvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $UvCmd) {
        Write-Host "[HINWEIS] 'uv' nicht gefunden. Installiere uv oder lege bridge/.venv manuell an." -ForegroundColor Yellow
    } else {
        $BridgePy = Join-Path $RepoRoot "bridge\.venv\Scripts\python.exe"
        if (-not (Test-Path $BridgePy)) {
            Write-Host "[INFO] Erstelle bridge/.venv..." -ForegroundColor Cyan
            & uv venv (Join-Path $RepoRoot "bridge\.venv") --python 3.12
            & uv pip install --python $BridgePy "mcp>=2.0.0" "numpy>=1.26.0" "scipy>=1.12.0" "soundfile>=0.12.1"
        } else {
            Write-Host "[OK] bridge/.venv bereits vorhanden." -ForegroundColor Green
        }

        $MlPy = Join-Path $RepoRoot "ml\.venv\Scripts\python.exe"
        if (-not (Test-Path $MlPy)) {
            Write-Host "[INFO] Erstelle ml/.venv (Basis-Pakete)..." -ForegroundColor Cyan
            & uv venv (Join-Path $RepoRoot "ml\.venv") --python 3.12
            & uv pip install --python $MlPy "numpy>=1.26.0" "scipy>=1.12.0" "soundfile>=0.12.1"
        } else {
            Write-Host "[OK] ml/.venv bereits vorhanden." -ForegroundColor Green
        }
    }
}

# 3. opencode.json dynamisch auf den aktuellen Ordner schreiben (für jeden PC/Benutzer!)
$OpenCodeConfig = @{
    "`$schema" = "https://opencode.ai/config.json"
    agent = @{
        "reaper-assistant" = @{
            description = "REAPER-Tonmeister-Assistent (nur reaper-agent MCP-Tools, keine Shell-/Web-/Datei-Tools)"
            mode = "primary"
            prompt = "Du bist ein freundlicher, handlungsorientierter Tonmeister-Assistent in REAPER. Nutze ausschließlich die ``reaper-agent`` MCP-Tools (get_state_snapshot, get_track_midi, apply_param_patch, apply_stage_midi, analyze_audio, transcribe_stem). Nutze ``get_track_midi(track_guid, start_sec, end_sec)`` um bestehende MIDI-Noten einer Spur zu lesen. Spickzettel REAPER Stock-Drums (ReaSynDr): Kick=36 (C2), Snare=38 (D2), Closed Hi-Hat=42 (F#2), Open Hi-Hat=46 (A#2), Crash=49 (C#3). Rufe analyze_audio höchstens 2-mal pro Anfrage auf (max. 1x vorher, 1x nachher). Antworte auf einfachem, freundlichem Deutsch ohne unnötigen Fachjargon."
            permission = @{
                bash = "deny"
                shell = "deny"
                write = "deny"
                edit = "deny"
                read = "deny"
                grep = "deny"
                glob = "deny"
                webfetch = "deny"
                websearch = "deny"
            }
        }
    }
    mcp = @{
        "reaper-agent" = @{
            type = "local"
            command = @(
                "$RepoSlash/bridge/.venv/Scripts/python.exe",
                "-m",
                "bridge.server"
            )
            environment = @{
                REAPER_AGENT_ROOT = $RepoSlash
            }
            enabled = $true
        }
    }
} | ConvertTo-Json -Depth 6
Set-Content -Path (Join-Path $RepoRoot "opencode.json") -Value $OpenCodeConfig -Encoding UTF8
Write-Host "[OK] opencode.json für $RepoSlash aktualisiert." -ForegroundColor Green

# 4. REAPER __startup.lua einrichten (startet Worker + ReaImGui-Sidebar automatisch!)
$StartupFile = Join-Path $ScriptsDir "__startup.lua"
$MarkerBegin = "-- BEGIN REAPER-AI-ASSISTANT AUTOSTART"
$MarkerEnd = "-- END REAPER-AI-ASSISTANT AUTOSTART"

$Snippet = @"
$MarkerBegin
do
  local worker_path = "$WorkerPath"
  if reaper.file_exists(worker_path) then
    local cmd_id = reaper.AddRemoveReaScript(true, 0, worker_path, true)
    if cmd_id and cmd_id ~= 0 then
      reaper.Main_OnCommand(cmd_id, 0)
    end
  end
  local sidebar_path = "$SidebarPath"
  if reaper.file_exists(sidebar_path) and reaper.ImGui_GetBuiltinPath then
    local sb_id = reaper.AddRemoveReaScript(true, 0, sidebar_path, true)
    if sb_id and sb_id ~= 0 then
      reaper.Main_OnCommand(sb_id, 0)
    end
  end
end
$MarkerEnd
"@

$Existing = if (Test-Path $StartupFile) { Get-Content -Raw -Encoding UTF8 $StartupFile } else { "" }
if ($Existing -match [regex]::Escape($MarkerBegin)) {
    $Pattern = [regex]::Escape($MarkerBegin) + "[\s\S]*?" + [regex]::Escape($MarkerEnd)
    $NewContent = [regex]::Replace($Existing, $Pattern, $Snippet)
    Set-Content -Path $StartupFile -Value $NewContent -Encoding UTF8
    Write-Host "[OK] REAPER Autostart in $StartupFile aktualisiert." -ForegroundColor Green
} else {
    $NewContent = if ([string]::IsNullOrWhiteSpace($Existing)) { $Snippet } else { $Existing.TrimEnd() + "`r`n`r`n" + $Snippet }
    Set-Content -Path $StartupFile -Value $NewContent -Encoding UTF8
    Write-Host "[OK] REAPER Autostart in $StartupFile eingetragen." -ForegroundColor Green
}

# 5. OpenCode CLI prüfen
$OpenCode = Get-Command opencode -ErrorAction SilentlyContinue
if ($OpenCode) {
    Write-Host "[OK] OpenCode CLI gefunden: $($OpenCode.Source)" -ForegroundColor Green
} else {
    Write-Host "[HINWEIS] OpenCode CLI noch nicht im PATH installiert." -ForegroundColor Yellow
    Write-Host "          Installiere OpenCode CLI und melde dich 1x mit OpenCode Go an." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "=== Fertig! ===" -ForegroundColor Green
Write-Host "1. REAPER neu starten -> die 'KI-Assistent'-Sidebar öffnet sich automatisch!"
Write-Host "2. Einmalig per Rechtsklick auf die Titelleiste der Sidebar -> 'Dock' -> an den rechten Rand ziehen."
Write-Host "   REAPER merkt sich die Position dauerhaft für jeden weiteren Start!"
