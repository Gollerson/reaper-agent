-- Session-level human-in-the-loop actions (Commit Stage & Rollback Turn)
-- Callable from the Dad-Harness Web UI buttons (never exposed to the LLM as a tool).

local json = require("json")

local M = {}

local MAX_UNDO_STEPS = 50

function M.commit_staged_tracks(job)
  local params = (type(job.params) == "table") and job.params or {}
  local target_guid = params.stage_track_guid
  if target_guid ~= nil then
    target_guid = tostring(target_guid)
    if target_guid == "" then
      target_guid = nil
    end
  end

  local committed = json.empty_array()
  local count = reaper.CountTracks(0)
  for i = 0, count - 1 do
    local tr = reaper.GetTrack(0, i)
    local guid = reaper.GetTrackGUID(tr)
    local _, name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
    if name:sub(1, 8) == "[STAGE] " then
      if target_guid == nil or guid == target_guid then
        local new_name = name:sub(9)
        if new_name == "" then
          new_name = "AI Spur"
        end
        reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", new_name, true)
        committed[#committed + 1] = {
          track_guid = guid,
          old_name = name,
          new_name = new_name,
        }
      end
    end
  end

  return {
    committed_count = #committed,
    committed_tracks = committed,
  }
end

function M.rollback_last_turn(_job)
  local top_label = reaper.Undo_CanUndo2(0)
  if not top_label then
    return {
      undone_steps = 0,
      turn_id = nil,
      message = "Es gibt aktuell keinen Undo-Schritt im Projekt.",
    }
  end

  local turn_id = top_label:match("^%[AI:([^%]]+)%]")
  if not turn_id then
    return {
      undone_steps = 0,
      turn_id = nil,
      top_undo_label = top_label,
      message = "Der letzte Schritt stammt nicht vom KI-Assistenten (" .. tostring(top_label) .. ").",
    }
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

  return {
    undone_steps = undone,
    turn_id = turn_id,
    message = string.format(
      "%d KI-Schritt(e) erfolgreich rückgängig gemacht.",
      undone
    ),
  }
end

return M
