-- REAPER Auto-Start Vorlage für %APPDATA%\REAPER\Scripts\__startup.lua
-- Startet agent_worker.lua automatisch und unsichtbar bei jedem REAPER-Start.
-- Wird von scripts/setup_for_dad.ps1 automatisch eingerichtet.

-- BEGIN REAPER-AI-ASSISTANT AUTOSTART
do
  local worker_path = "C:/Users/miron/reaper-agent/reaper/agent_worker.lua"
  if reaper.file_exists(worker_path) then
    local cmd_id = reaper.AddRemoveReaScript(true, 0, worker_path, true)
    if cmd_id and cmd_id ~= 0 then
      reaper.Main_OnCommand(cmd_id, 0)
    end
  end
end
-- END REAPER-AI-ASSISTANT AUTOSTART
