-- 1-click REAPER toolbar button: promotes all [STAGE] tracks to normal tracks.

local committed = 0
local count = reaper.CountTracks(0)

reaper.PreventUIRefresh(1)
reaper.Undo_BeginBlock2(0)
for i = 0, count - 1 do
  local tr = reaper.GetTrack(0, i)
  local _, name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
  if name:sub(1, 8) == "[STAGE] " then
    local new_name = name:sub(9)
    if new_name == "" then
      new_name = "AI Spur"
    end
    reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", new_name, true)
    committed = committed + 1
  end
end
reaper.Undo_EndBlock2(0, "KI-Entwurf übernehmen", -1)
reaper.PreventUIRefresh(-1)
reaper.UpdateArrange()
reaper.TrackList_AdjustWindows(false)

if committed == 0 then
  reaper.MB(
    "Es gibt aktuell keine [STAGE]-Spuren zum Übernehmen.",
    "KI-Assistent – Übernehmen",
    0
  )
else
  reaper.ShowConsoleMsg(
    string.format("[REAPER-AI] %d [STAGE]-Spur(en) übernommen.\n", committed)
  )
end
