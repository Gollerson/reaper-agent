-- Popup-free non-destructive MIDI staging handler (Phase 2).
-- Creates/updates a [STAGE] <Name> track, optionally wires a MIDI-only Send
-- (I_SRCCHAN = -1, I_MIDIFLAGS = 0) to an existing VSTi track, and writes events
-- directly via CreateNewMIDIItemInProj + MIDI_SetAllEvts (zero InsertMedia popups).
-- Event times (`note.start_sec`, `note.end_sec`, `cc.time_sec`, `pb.time_sec`)
-- are relative to `start_sec`.

local M = {}

local function clamp_int(val, lo, hi, default_val)
  local n = tonumber(val)
  if n == nil or n ~= n then
    return default_val
  end
  n = math.floor(n + 0.5)
  if n < lo then
    return lo
  elseif n > hi then
    return hi
  end
  return n
end

local function find_track_by_guid(guid)
  local count = reaper.CountTracks(0)
  for i = 0, count - 1 do
    local tr = reaper.GetTrack(0, i)
    if reaper.GetTrackGUID(tr) == guid then
      return tr, i
    end
  end
  return nil, nil
end

local function find_track_by_name(name)
  local count = reaper.CountTracks(0)
  for i = 0, count - 1 do
    local tr = reaper.GetTrack(0, i)
    local _, tr_name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
    if tr_name == name then
      return tr, i
    end
  end
  return nil, nil
end

local function ensure_midi_only_send(stage_tr, dest_tr)
  local send_count = reaper.GetTrackNumSends(stage_tr, 0)
  for s = 0, send_count - 1 do
    local existing_dest = reaper.GetTrackSendInfo_Value(stage_tr, 0, s, "P_DESTTRACK")
    if existing_dest == dest_tr then
      reaper.SetTrackSendInfo_Value(stage_tr, 0, s, "I_SRCCHAN", -1)
      reaper.SetTrackSendInfo_Value(stage_tr, 0, s, "I_MIDIFLAGS", 0)
      return s, false
    end
  end

  local send_idx = reaper.CreateTrackSend(stage_tr, dest_tr)
  if send_idx < 0 then
    error("Failed to create MIDI-only send from stage track to destination track")
  end
  reaper.SetTrackSendInfo_Value(stage_tr, 0, send_idx, "I_SRCCHAN", -1)
  reaper.SetTrackSendInfo_Value(stage_tr, 0, send_idx, "I_MIDIFLAGS", 0)
  return send_idx, true
end

function M.apply_stage_midi(job)
  local params = (type(job.params) == "table") and job.params or {}
  local raw_name = tostring(params.stage_name or ""):match("^%s*(.-)%s*$")
  if not raw_name or raw_name == "" then
    error("INVALID_PARAMS: 'stage_name' must be a non-empty string")
  end

  local stage_track_name = raw_name
  if stage_track_name:sub(1, 8) ~= "[STAGE] " then
    stage_track_name = "[STAGE] " .. stage_track_name
  end

  local start_sec = tonumber(params.start_sec) or 0.0
  if start_sec < 0 then
    error("INVALID_PARAMS: 'start_sec' must be >= 0")
  end

  local duration_sec = tonumber(params.duration_sec)
  local notes = (type(params.notes) == "table") and params.notes or {}
  local ccs = (type(params.ccs) == "table") and params.ccs or {}
  local pitch_bends = (type(params.pitch_bends) == "table") and params.pitch_bends or {}
  local replace_existing = (params.replace_existing ~= false)
  local route_to_guid = params.route_to_track_guid
  if route_to_guid ~= nil then
    route_to_guid = tostring(route_to_guid)
    if route_to_guid == "" then
      route_to_guid = nil
    end
  end

  -- Resolve optional destination VSTi track before modifying project
  local dest_tr, dest_idx = nil, nil
  if route_to_guid then
    dest_tr, dest_idx = find_track_by_guid(route_to_guid)
    if not dest_tr then
      error("INVALID_PARAMS: route_to_track_guid not found: " .. route_to_guid)
    end
  end

  -- Find or create [STAGE] track (directly after destination track when routing)
  local stage_tr = find_track_by_name(stage_track_name)
  if not stage_tr then
    local insert_idx = (dest_idx ~= nil) and (dest_idx + 1) or reaper.CountTracks(0)
    reaper.InsertTrackAtIndex(insert_idx, true)
    stage_tr = reaper.GetTrack(0, insert_idx)
    if not stage_tr then
      error("Failed to create stage track '" .. stage_track_name .. "'")
    end
    reaper.GetSetMediaTrackInfo_String(stage_tr, "P_NAME", stage_track_name, true)
  end

  local stage_track_guid = reaper.GetTrackGUID(stage_tr)

  if dest_tr and stage_track_guid == route_to_guid then
    error("INVALID_PARAMS: stage track cannot route MIDI to itself")
  end

  local send_created = false
  if dest_tr then
    local _, created = ensure_midi_only_send(stage_tr, dest_tr)
    send_created = created
  end

  if replace_existing then
    for i = reaper.CountTrackMediaItems(stage_tr) - 1, 0, -1 do
      local old_item = reaper.GetTrackMediaItem(stage_tr, i)
      if old_item then
        reaper.DeleteTrackMediaItem(stage_tr, old_item)
      end
    end
  end

local function resolve_note_timing(n, idx)
  local raw_start = n.start_sec
  if raw_start == nil then raw_start = n.start end
  if raw_start == nil then raw_start = n.time_sec end
  if raw_start == nil then raw_start = n.time end
  local rel_start = tonumber(raw_start)
  if rel_start == nil then
    error(string.format(
      "INVALID_PARAMS: notes[%d] is missing 'start_sec' (or 'start')",
      idx - 1
    ))
  end
  if rel_start < 0 then rel_start = 0.0 end

  local raw_end = n.end_sec
  if raw_end == nil then raw_end = n["end"] end
  local rel_end = tonumber(raw_end)
  if rel_end == nil then
    local raw_dur = n.duration_sec
    if raw_dur == nil then raw_dur = n.duration end
    if raw_dur == nil then raw_dur = n.dur end
    local dur = tonumber(raw_dur) or 0.1
    if dur < 0.001 then dur = 0.001 end
    rel_end = rel_start + dur
  end
  if rel_end < rel_start then rel_end = rel_start end
  return rel_start, rel_end
end

local function resolve_event_time(ev)
  local raw = ev.time_sec
  if raw == nil then raw = ev.time end
  if raw == nil then raw = ev.start_sec end
  if raw == nil then raw = ev.start end
  return math.max(0.0, tonumber(raw) or 0.0)
end

  -- Compute item end time covering all events relative to start_sec
  local max_event_end = start_sec + 0.1
  if duration_sec and duration_sec > 0 then
    max_event_end = math.max(max_event_end, start_sec + duration_sec)
  end
  for i = 1, #notes do
    local n = notes[i]
    if type(n) == "table" then
      local _, rel_end = resolve_note_timing(n, i)
      local ne = start_sec + rel_end
      if ne > max_event_end then
        max_event_end = ne
      end
    end
  end
  for i = 1, #ccs do
    local c = ccs[i]
    if type(c) == "table" then
      local ct = start_sec + resolve_event_time(c)
      if ct > max_event_end then
        max_event_end = ct
      end
    end
  end
  for i = 1, #pitch_bends do
    local pb = pitch_bends[i]
    if type(pb) == "table" then
      local pt = start_sec + resolve_event_time(pb)
      if pt > max_event_end then
        max_event_end = pt
      end
    end
  end
  local end_sec = max_event_end

  local item = reaper.CreateNewMIDIItemInProj(stage_tr, start_sec, end_sec, false)
  if not item then
    error("Failed to create MIDI item on stage track")
  end
  local take = reaper.GetActiveTake(item)
  if not take then
    error("Failed to retrieve active take of newly created MIDI item")
  end
  reaper.GetSetMediaItemTakeInfo_String(take, "P_NAME", stage_track_name, true)

  -- Convert events to PPQ aligned to REAPER's tempo map
  local events = {}
  local seq = 0
  local note_count = 0
  local cc_count = 0
  local pb_count = 0

  local function push_event(ppq, prio, msg)
    seq = seq + 1
    events[#events + 1] = {
      ppq = math.max(0, ppq),
      prio = prio,
      seq = seq,
      msg = msg,
    }
  end

  for i = 1, #notes do
    local n = notes[i]
    if type(n) == "table" then
      local rel_start, rel_end = resolve_note_timing(n, i)
      local pitch = clamp_int(n.pitch, 0, 127, 60)
      local vel = clamp_int(n.velocity, 1, 127, 100)
      local ch = clamp_int(n.channel, 0, 15, 0)

      local on_ppq = math.floor(reaper.MIDI_GetPPQPosFromProjTime(take, start_sec + rel_start) + 0.5)
      local off_ppq = math.floor(reaper.MIDI_GetPPQPosFromProjTime(take, start_sec + rel_end) + 0.5)
      if off_ppq <= on_ppq then
        off_ppq = on_ppq + 1
      end

      push_event(on_ppq, 3, string.char(0x90 + ch, pitch, vel))
      push_event(off_ppq, 1, string.char(0x80 + ch, pitch, 0))
      note_count = note_count + 1
    end
  end

  for i = 1, #ccs do
    local c = ccs[i]
    if type(c) == "table" then
      local rel_t = resolve_event_time(c)
      local cc_num = clamp_int(c.cc, 0, 127, 1)
      local cc_val = clamp_int(c.value, 0, 127, 0)
      local ch = clamp_int(c.channel, 0, 15, 0)
      local ppq = math.floor(reaper.MIDI_GetPPQPosFromProjTime(take, start_sec + rel_t) + 0.5)
      push_event(ppq, 2, string.char(0xB0 + ch, cc_num, cc_val))
      cc_count = cc_count + 1
    end
  end

  for i = 1, #pitch_bends do
    local pb = pitch_bends[i]
    if type(pb) == "table" then
      local rel_t = resolve_event_time(pb)
      local val = clamp_int(pb.value, 0, 16383, 8192)
      local ch = clamp_int(pb.channel, 0, 15, 0)
      local lsb = val & 0x7F
      local msb = (val >> 7) & 0x7F
      local ppq = math.floor(reaper.MIDI_GetPPQPosFromProjTime(take, start_sec + rel_t) + 0.5)
      push_event(ppq, 2, string.char(0xE0 + ch, lsb, msb))
      pb_count = pb_count + 1
    end
  end

  table.sort(events, function(a, b)
    if a.ppq ~= b.ppq then
      return a.ppq < b.ppq
    end
    if a.prio ~= b.prio then
      return a.prio < b.prio
    end
    return a.seq < b.seq
  end)

  local chunks = {}
  local prev_ppq = 0
  for i = 1, #events do
    local ev = events[i]
    local delta = ev.ppq - prev_ppq
    chunks[#chunks + 1] = string.pack("<i4Bs4", delta, 0, ev.msg)
    prev_ppq = ev.ppq
  end

  -- Mandatory All-Notes-Off end-of-take marker for MIDI_SetAllEvts
  local item_end_ppq = math.floor(reaper.MIDI_GetPPQPosFromProjTime(take, end_sec) + 0.5)
  local final_ppq = math.max(item_end_ppq, prev_ppq)
  chunks[#chunks + 1] = string.pack("<i4Bs4", final_ppq - prev_ppq, 0, string.char(0xB0, 0x7B, 0x00))

  local ok_set = reaper.MIDI_SetAllEvts(take, table.concat(chunks))
  if not ok_set then
    error("reaper.MIDI_SetAllEvts returned false")
  end
  reaper.MIDI_Sort(take)

  local _, item_guid = reaper.GetSetMediaItemInfo_String(item, "GUID", "", false)

  return {
    stage_track_guid = stage_track_guid,
    stage_track_name = stage_track_name,
    item_guid = item_guid,
    start_sec = start_sec,
    end_sec = end_sec,
    note_count = note_count,
    cc_count = cc_count,
    pitch_bend_count = pb_count,
    routed_to_track_guid = route_to_guid,
    send_created = send_created,
  }
end

return M
