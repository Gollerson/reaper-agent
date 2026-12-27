-- On-demand MIDI note/CC reader for a single track & time window.
-- Keeps get_state_snapshot lean while allowing models to inspect exact notes
-- without ever reading raw .rpp files.

local json = require("json")

local M = {}

local NOTE_NAMES = { "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" }

local function pitch_to_name(pitch)
  local p = math.floor(tonumber(pitch) or 0)
  if p < 0 then p = 0 elseif p > 127 then p = 127 end
  local name = NOTE_NAMES[(p % 12) + 1]
  local octave = math.floor(p / 12) - 1
  return name .. tostring(octave)
end

local function find_track_by_guid(track_guid)
  local count = reaper.CountTracks(0)
  for i = 0, count - 1 do
    local tr = reaper.GetTrack(0, i)
    if tr and reaper.GetTrackGUID(tr) == track_guid then
      return tr, i
    end
  end
  return nil, nil
end

local function round4(x)
  return math.floor(x * 10000 + 0.5) / 10000
end

function M.get_track_midi(job)
  local params = (type(job.params) == "table") and job.params or {}
  local track_guid = tostring(params.track_guid or "")
  if track_guid == "" then
    error("INVALID_PARAMS: 'track_guid' is required")
  end

  local tr, track_idx = find_track_by_guid(track_guid)
  if not tr then
    error("TRACK_NOT_FOUND: track_guid not found: '" .. track_guid .. "'")
  end

  local start_sec = tonumber(params.start_sec)
  local end_sec = tonumber(params.end_sec)
  if start_sec ~= nil and start_sec < 0 then
    start_sec = 0.0
  end
  if start_sec ~= nil and end_sec ~= nil and end_sec < start_sec then
    error("INVALID_PARAMS: 'end_sec' must be >= 'start_sec'")
  end

  local max_notes = math.floor(tonumber(params.max_notes) or 400)
  if max_notes < 1 then max_notes = 1 end
  if max_notes > 2000 then max_notes = 2000 end

  local include_ccs = (params.include_ccs == true)
  local include_muted = (params.include_muted == true)
  local max_ccs = math.floor(tonumber(params.max_ccs) or 400)
  if max_ccs < 1 then max_ccs = 1 end
  if max_ccs > 2000 then max_ccs = 2000 end

  local _, track_name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
  local item_count = reaper.CountTrackMediaItems(tr)

  local all_notes = {}
  local all_ccs = {}
  local midi_items_scanned = 0

  for i = 0, item_count - 1 do
    local item = reaper.GetTrackMediaItem(tr, i)
    if item then
      local item_pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
      local item_len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
      local item_end = item_pos + item_len
      local item_muted = (reaper.GetMediaItemInfo_Value(item, "B_MUTE") == 1)

      local overlaps = true
      if start_sec ~= nil and item_end < start_sec then
        overlaps = false
      end
      if end_sec ~= nil and item_pos > end_sec then
        overlaps = false
      end

      if overlaps and (include_muted or not item_muted) then
        local take = reaper.GetActiveTake(item)
        if take and reaper.TakeIsMIDI(take) then
          midi_items_scanned = midi_items_scanned + 1
          local _, note_cnt, cc_cnt, _ = reaper.MIDI_CountEvts(take)

          for n = 0, note_cnt - 1 do
            local ok, _, muted, startppq, endppq, chan, pitch, vel = reaper.MIDI_GetNote(take, n)
            if ok and (include_muted or not muted) then
              local n_start = reaper.MIDI_GetProjTimeFromPPQPos(take, startppq)
              local n_end = reaper.MIDI_GetProjTimeFromPPQPos(take, endppq)
              if n_end < n_start then n_end = n_start end

              -- Clip against item bounds (MIDI items can hold events outside trimmed edges)
              if n_end >= item_pos and n_start <= item_end then
                local in_window = true
                if start_sec ~= nil and n_end < start_sec then
                  in_window = false
                end
                if end_sec ~= nil and n_start > end_sec then
                  in_window = false
                end
                if in_window then
                  local entry = {
                    start_sec = round4(n_start),
                    end_sec = round4(n_end),
                    duration_sec = round4(n_end - n_start),
                    pitch = pitch,
                    note_name = pitch_to_name(pitch),
                    velocity = vel,
                    channel = chan,
                  }
                  if muted then
                    entry.muted = true
                  end
                  all_notes[#all_notes + 1] = entry
                end
              end
            end
          end

          if include_ccs then
            for c = 0, cc_cnt - 1 do
              local ok, _, muted, ppqpos, chanmsg, chan, msg2, msg3 = reaper.MIDI_GetCC(take, c)
              if ok and chanmsg == 176 and (include_muted or not muted) then
                local c_time = reaper.MIDI_GetProjTimeFromPPQPos(take, ppqpos)
                if c_time >= item_pos and c_time <= item_end then
                  local in_window = true
                  if start_sec ~= nil and c_time < start_sec then
                    in_window = false
                  end
                  if end_sec ~= nil and c_time > end_sec then
                    in_window = false
                  end
                  if in_window then
                    all_ccs[#all_ccs + 1] = {
                      time_sec = round4(c_time),
                      cc = msg2,
                      value = msg3,
                      channel = chan,
                    }
                  end
                end
              end
            end
          end
        end
      end
    end
  end

  table.sort(all_notes, function(a, b)
    if a.start_sec ~= b.start_sec then
      return a.start_sec < b.start_sec
    end
    return a.pitch < b.pitch
  end)

  -- Build compact pitch histogram over all matching notes before truncation
  local pitch_counts = {}
  local min_pitch = nil
  local max_pitch = nil
  local first_sec = nil
  local last_sec = nil
  for i = 1, #all_notes do
    local n = all_notes[i]
    pitch_counts[n.pitch] = (pitch_counts[n.pitch] or 0) + 1
    if min_pitch == nil or n.pitch < min_pitch then min_pitch = n.pitch end
    if max_pitch == nil or n.pitch > max_pitch then max_pitch = n.pitch end
    if first_sec == nil or n.start_sec < first_sec then first_sec = n.start_sec end
    if last_sec == nil or n.end_sec > last_sec then last_sec = n.end_sec end
  end

  local unique_pitches = json.empty_array()
  local sorted_pitches = {}
  for p, _ in pairs(pitch_counts) do
    sorted_pitches[#sorted_pitches + 1] = p
  end
  table.sort(sorted_pitches)
  for i = 1, #sorted_pitches do
    local p = sorted_pitches[i]
    unique_pitches[#unique_pitches + 1] = {
      pitch = p,
      note_name = pitch_to_name(p),
      count = pitch_counts[p],
    }
  end

  local total_notes = #all_notes
  local truncated = false
  local out_notes = json.empty_array()
  for i = 1, math.min(total_notes, max_notes) do
    out_notes[#out_notes + 1] = all_notes[i]
  end
  if total_notes > max_notes then
    truncated = true
  end

  local result = {
    track_guid = track_guid,
    track_index = track_idx,
    track_name = track_name,
    window = {
      start_sec = start_sec,
      end_sec = end_sec,
    },
    midi_items_scanned = midi_items_scanned,
    total_notes = total_notes,
    returned_notes = #out_notes,
    truncated = truncated,
    summary = {
      unique_pitches = unique_pitches,
      min_pitch = min_pitch,
      max_pitch = max_pitch,
      first_note_sec = first_sec,
      last_note_sec = last_sec,
    },
    notes = out_notes,
  }

  if include_ccs then
    table.sort(all_ccs, function(a, b)
      if a.time_sec ~= b.time_sec then
        return a.time_sec < b.time_sec
      end
      return a.cc < b.cc
    end)
    local out_ccs = json.empty_array()
    for i = 1, math.min(#all_ccs, max_ccs) do
      out_ccs[#out_ccs + 1] = all_ccs[i]
    end
    result.total_ccs = #all_ccs
    result.ccs_truncated = (#all_ccs > max_ccs)
    result.ccs = out_ccs
  end

  return result
end

return M
