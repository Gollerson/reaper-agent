# Einmalige Einrichtung für Dads PC (REAPER Autostart + Prüfungen)
# Ausführen in PowerShell im Ordner c:\Users\miron\reaper-agent:
#   powershell -ExecutionPolicy Bypass -File scripts\setup_for_dad.ps1

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$WorkerPath = ($RepoRoot + "\reaper\agent_worker.lua") -replace "\\", "/"
$LauncherPath = ($RepoRoot + "\reaper\ai_open_assistant.lua") -replace "\\", "/"

Write-Host "=== REAPER KI-Assistent Setup ===" -ForegroundColor Cyan
Write-Host "Repo-Ordner: $RepoRoot"

# 1. REAPER __startup.lua einrichten (idempotent)
$ReaperScriptsDir = Join-Path $env:APPDATA "REAPER\Scripts"
if (-not (Test-Path $ReaperScriptsDir)) {
    New-Item -ItemType Directory -Path $ReaperScriptsDir -Force | Out-Null
}
$StartupFile = Join-Path $ReaperScriptsDir "__startup.lua"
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
end
$MarkerEnd
"@

$Existing = if (Test-Path $StartupFile) { Get-Content -Raw -Encoding UTF8 $StartupFile } else { "" }
if ($Existing -match [regex]::Escape($MarkerBegin)) {
    Write-Host "[OK] REAPER Autostart ist bereits in $StartupFile eingetragen." -ForegroundColor Green
} else {
    $NewContent = if ([string]::IsNullOrWhiteSpace($Existing)) { $Snippet } else { $Existing.TrimEnd() + "`r`n`r`n" + $Snippet }
    Set-Content -Path $StartupFile -Value $NewContent -Encoding UTF8
    Write-Host "[OK] REAPER Autostart in $StartupFile eingetragen." -ForegroundColor Green
}

# 2. OpenCode CLI prüfen
$OpenCode = Get-Command opencode -ErrorAction SilentlyContinue
if ($OpenCode) {
    Write-Host "[OK] OpenCode CLI gefunden: $($OpenCode.Source)" -ForegroundColor Green
} else {
    Write-Host "[HINWEIS] OpenCode CLI ist noch nicht im PATH installiert." -ForegroundColor Yellow
    Write-Host "          Installiere OpenCode CLI und melde dich 1x mit deinem OpenCode-Go-Konto an." -ForegroundColor Yellow
}

# 3. Letzter 1-Mal-Klick in REAPER
Write-Host ""
Write-Host "=== Letzter Schritt (einmalig in REAPER) ===" -ForegroundColor Cyan
Write-Host "1. REAPER öffnen (agent_worker.lua startet jetzt automatisch im Hintergrund!)."
Write-Host "2. Actions -> Show action list -> New action -> Load ReaScript:"
Write-Host "   $LauncherPath"
Write-Host "3. Rechtsklick auf die Toolbar -> Customize toolbar -> Add ->"
Write-Host "   'Script: ai_open_assistant.lua' als Button 'KI-Assistent' ablegen -> Save."
Write-Host ""
Write-Host "Fertig! Ab dann reicht für deinen Dad ein einziger Klick auf 'KI-Assistent'." -ForegroundColor Green
