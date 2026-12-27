-- 1-click REAPER toolbar rollback for the most recent [AI:<turn_id>] turn.
-- Reverts all consecutive top undo blocks matching the latest AI turn ID.

local MAX_UNDO_STEPS = 50

local top_label = reaper.Undo_CanUndo2(0)
if not top_label then
  reaper.MB(
    "Es gibt aktuell keinen Undo-Schritt im Projekt.",
    "AI Rollback",
    0
  )
  return
end

local turn_id = top_label:match("^%[AI:([^%]]+)%]")
if not turn_id then
  reaper.MB(
    "Der oberste Undo-Schritt stammt nicht von der AI-Bridge:\n\n"
      .. tostring(top_label)
      .. "\n\nEs wurde nichts zurückgerollt.",
    "AI Rollback",
    0
  )
  return
end

local prefix = "[AI:" .. turn_id .. "]"
local undone = 0

reaper.PreventUIRefresh(1)
while undone < MAX_UNDO_STEPS do
  local cur = reaper.Undo_CanUndo2(0)
  if not cur or cur:sub(1, #prefix) ~= prefix then
    break
  end
  reaper.Undo_DoUndo2(0)
  undone = undone + 1
end
reaper.PreventUIRefresh(-1)
reaper.UpdateArrange()
reaper.TrackList_AdjustWindows(false)

reaper.ShowConsoleMsg(
  string.format(
    "[REAPER-AI] Rollback abgeschlossen: %d Schritt(e) für Turn '%s' zurückgerollt.\n",
    undone,
    turn_id
  )
)
