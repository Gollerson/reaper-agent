-- Read-only 2-stage REAPER project state snapshot handler (Phase 2).
-- Default mode returns a lean skeleton + UI context (no 512-2048+ Kontakt/AD2 param dumps).
-- Detail mode expands FX params only for requested track/FX GUIDs or param_query.

local json = require("json")

local M = {}

local DEFAULT_MAX_ITEMS_PER_TRACK = 50
local DEFAULT_MAX_PARAMS_PER_FX = 128

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

local function linear_to_db(vol)
  if type(vol) ~= "number" or vol <= 1e-7 then
    return -150.0
  end
  return 20.0 * math.log(vol, 10)
end

local function round4(n)
  if type(n) ~= "number" then
    return "0.0000"
  end
  return string.format("%.4f", n)
end

-- Dual 32-bit FNV-1a hash (16 hex chars) over musical/mix state only.
-- Uses Lua 5.3/5.4 64-bit integer bitwise ops (exact, no float53 overflow).
local function hash_new()
  return { h1 = 0x811c9dc5, h2 = 0x9e3779b9 }
end

local function hash_update(state, str)
  local h1 = state.h1
  local h2 = state.h2
  local s = tostring(str or "")
  for i = 1, #s do
    local b = s:byte(i)
    h1 = ((h1 ~ b) * 0x01000193) & 0xFFFFFFFF
    h2 = ((h2 ~ b) * 0x01000193) & 0xFFFFFFFF
  end
  -- Field separator so ("ab","c") ~= ("a","bc")
  h1 = ((h1 ~ 0x1F) * 0x01000193) & 0xFFFFFFFF
  h2 = ((h2 ~ 0x1D) * 0x01000193) & 0xFFFFFFFF
  state.h1 = h1
  state.h2 = h2
end

local function hash_hex(state)
  return string.format("%08x%08x", state.h1, state.h2)
end

local function make_guid_set(list)
  if type(list) ~= "table" or #list == 0 then
    return nil
  end
  local set = {}
  for i = 1, #list do
    local v = list[i]
    if type(v) == "string" and v ~= "" then
      set[v] = true
    end
  end
  if next(set) == nil then
    return nil
  end
  return set
end

local function parse_query_tokens(query)
  if type(query) ~= "string" then
    return nil
  end
  local trimmed = query:match("^%s*(.-)%s*$")
  if not trimmed or trimmed == "" then
    return nil
  end
  local tokens = {}
  for part in trimmed:gmatch("[^|]+") do
    local tok = part:match("^%s*(.-)%s*$")
    if tok and tok ~= "" then
      tokens[#tokens + 1] = tok:lower()
    end
  end
  if #tokens == 0 then
    return nil
  end
  return tokens
end

local function is_empty_param_name(name)
  if type(name) ~= "string" then
    return true
  end
  local trimmed = name:match("^%s*(.-)%s*$")
  if not trimmed or trimmed == "" then
    return true
  end
  if trimmed:match("^#%d+$") then
    return true
  end
  if trimmed:match("^MIDI CC ") then
    return true
  end
  if trimmed:match("^Unassigned") or trimmed:match("^Reserved") then
    return true
  end
  return false
end

local function matches_query(name, tokens)
  if not tokens then
    return true
  end
  local lower = tostring(name or ""):lower()
  for i = 1, #tokens do
    if lower:find(tokens[i], 1, true) then
      return true
    end
  end
  return false
end

local function get_take_source_path(take)
  local src = reaper.GetMediaItemTake_Source(take)
  if not src then
    return ""
  end
  local path = reaper.GetMediaSourceFileName(src) or ""
  if path == "" and reaper.GetMediaSourceParent then
    local parent = reaper.GetMediaSourceParent(src)
    if parent then
      path = reaper.GetMediaSourceFileName(parent) or ""
    end
  end
  return path
end

local function build_item_summary(item, track_guid)
  local pos = reaper.GetMediaItemInfo_Value(item, "D_POSITION")
  local len = reaper.GetMediaItemInfo_Value(item, "D_LENGTH")
  local _, item_guid = reaper.GetSetMediaItemInfo_String(item, "GUID", "", false)
  local take = reaper.GetActiveTake(item)

  local take_name = ""
  local is_midi = false
  local start_offset_sec = 0.0
  local source_path = ""

  if take then
    take_name = reaper.GetTakeName(take) or ""
    is_midi = reaper.TakeIsMIDI(take)
    start_offset_sec = reaper.GetMediaItemTakeInfo_Value(take, "D_STARTOFFS")
    if not is_midi then
      source_path = get_take_source_path(take)
    end
  end

  return {
    item_guid = item_guid,
    track_guid = track_guid,
    start_sec = pos,
    end_sec = pos + len,
    length_sec = len,
    take_name = take_name,
    is_midi = is_midi,
    start_offset_sec = start_offset_sec,
    source_path = source_path,
  }
end

local function collect_ui_context()
  local sel_start, sel_end = reaper.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
  local selected_tracks = json.empty_array()
  local sel_tr_count = reaper.CountSelectedTracks(0)
  for i = 0, sel_tr_count - 1 do
    local tr = reaper.GetSelectedTrack(0, i)
    if tr then
      selected_tracks[#selected_tracks + 1] = reaper.GetTrackGUID(tr)
    end
  end

  local selected_items = json.empty_array()
  local sel_item_count = reaper.CountSelectedMediaItems(0)
  for i = 0, sel_item_count - 1 do
    local item = reaper.GetSelectedMediaItem(0, i)
    if item then
      local tr = reaper.GetMediaItem_Track(item)
      local tr_guid = tr and reaper.GetTrackGUID(tr) or ""
      selected_items[#selected_items + 1] = build_item_summary(item, tr_guid)
    end
  end

  return {
    time_selection = {
      start_sec = sel_start,
      end_sec = sel_end,
      active = (sel_end > sel_start),
    },
    edit_cursor_sec = reaper.GetCursorPositionEx(0),
    selected_tracks = selected_tracks,
    selected_items = selected_items,
  }
end

local function collect_tempo_markers()
  local markers = json.empty_array()
  local count = reaper.CountTempoTimeSigMarkers(0)
  for i = 0, count - 1 do
    local ok, timepos, measurepos, beatpos, bpm, ts_num, ts_den, linear =
      reaper.GetTempoTimeSigMarker(0, i)
    if ok then
      markers[#markers + 1] = {
        index = i,
        time_sec = timepos,
        measure = measurepos,
        beat = beatpos,
        bpm = bpm,
        timesig_num = ts_num,
        timesig_denom = ts_den,
        linear_tempo = (linear == true),
      }
    end
  end
  return markers
end

local function resolve_options(params)
  local p = (type(params) == "table") and params or {}
  local track_guid_set = make_guid_set(p.track_guids)
  local fx_guid_set = make_guid_set(p.fx_guids)
  local query_tokens = parse_query_tokens(p.param_query)

  local include_fx_params = p.include_fx_params
  if include_fx_params == nil then
    include_fx_params = (fx_guid_set ~= nil or query_tokens ~= nil)
  end

  local include_items = (p.include_items ~= false)
  local include_empty_params = (p.include_empty_params == true)
  local max_items = tonumber(p.max_items_per_track) or DEFAULT_MAX_ITEMS_PER_TRACK
  local max_params = tonumber(p.max_params_per_fx) or DEFAULT_MAX_PARAMS_PER_FX

  return {
    track_guid_set = track_guid_set,
    fx_guid_set = fx_guid_set,
    query_tokens = query_tokens,
    include_fx_params = (include_fx_params == true),
    include_items = include_items,
    include_empty_params = include_empty_params,
    max_items_per_track = math.max(0, math.floor(max_items)),
    max_params_per_fx = math.max(1, math.floor(max_params)),
  }
end

local function build_snapshot(params)
  local opts = resolve_options(params)
  local h = hash_new()

  local _, proj_path = reaper.EnumProjects(-1)
  local is_dirty = (reaper.IsProjectDirty(0) == 1)
  local timesig_num, timesig_denom, bpm = reaper.TimeMap_GetTimeSigAtTime(0, 0)
  local tempo_markers = collect_tempo_markers()

  hash_update(h, "proj")
  hash_update(h, round4(bpm))
  hash_update(h, tostring(timesig_num) .. "/" .. tostring(timesig_denom))
  for i = 1, #tempo_markers do
    local m = tempo_markers[i]
    hash_update(h, round4(m.time_sec))
    hash_update(h, round4(m.bpm))
    hash_update(h, tostring(m.timesig_num) .. "/" .. tostring(m.timesig_denom))
  end

  local tracks = json.empty_array()
  local track_count = reaper.CountTracks(0)

  for t = 0, track_count - 1 do
    local tr = reaper.GetTrack(0, t)
    local track_guid = reaper.GetTrackGUID(tr)
    local _, track_name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
    local mute = (reaper.GetMediaTrackInfo_Value(tr, "B_MUTE") == 1)
    local solo_mode = math.floor(reaper.GetMediaTrackInfo_Value(tr, "I_SOLO") + 0.5)
    local solo = (solo_mode > 0)
    local vol_lin = reaper.GetMediaTrackInfo_Value(tr, "D_VOL")
    local vol_db = linear_to_db(vol_lin)
    local pan = reaper.GetMediaTrackInfo_Value(tr, "D_PAN")
    local folder_depth = math.floor(reaper.GetMediaTrackInfo_Value(tr, "I_FOLDERDEPTH") + 0.5)
    local rec_arm = (reaper.GetMediaTrackInfo_Value(tr, "I_RECARM") == 1)

    hash_update(h, "tr")
    hash_update(h, track_guid)
    hash_update(h, track_name)
    hash_update(h, mute and "1" or "0")
    hash_update(h, tostring(solo_mode))
    hash_update(h, round4(vol_lin))
    hash_update(h, round4(pan))

    -- Sends
    local sends = json.empty_array()
    local send_count = reaper.GetTrackNumSends(tr, 0)
    for s = 0, send_count - 1 do
      local dest_tr = reaper.GetTrackSendInfo_Value(tr, 0, s, "P_DESTTRACK")
      local dest_guid = ""
      local dest_name = ""
      if dest_tr then
        dest_guid = reaper.GetTrackGUID(dest_tr)
        _, dest_name = reaper.GetSetMediaTrackInfo_String(dest_tr, "P_NAME", "", false)
      end
      local s_vol = reaper.GetTrackSendInfo_Value(tr, 0, s, "D_VOL")
      local s_mute = (reaper.GetTrackSendInfo_Value(tr, 0, s, "B_MUTE") == 1)
      local s_src_chan = math.floor(reaper.GetTrackSendInfo_Value(tr, 0, s, "I_SRCCHAN") + 0.5)
      local s_midi_flags = math.floor(reaper.GetTrackSendInfo_Value(tr, 0, s, "I_MIDIFLAGS") + 0.5)

      hash_update(h, "send")
      hash_update(h, tostring(s))
      hash_update(h, dest_guid)
      hash_update(h, round4(s_vol))
      hash_update(h, s_mute and "1" or "0")
      hash_update(h, tostring(s_src_chan))
      hash_update(h, tostring(s_midi_flags))

      sends[#sends + 1] = {
        send_index = s,
        dest_track_guid = dest_guid,
        dest_track_name = dest_name,
        volume_linear = s_vol,
        volume_db = linear_to_db(s_vol),
        mute = s_mute,
        src_chan = s_src_chan,
        midi_flags = s_midi_flags,
      }
    end

    -- FX chain
    local track_matches_filter = (not opts.track_guid_set) or (opts.track_guid_set[track_guid] == true)
    local fx_list = json.empty_array()
    local fx_count = reaper.TrackFX_GetCount(tr)

    for f = 0, fx_count - 1 do
      local fx_guid = reaper.TrackFX_GetFXGUID(tr, f) or ""
      local _, fx_name = reaper.TrackFX_GetFXName(tr, f)
      local fx_enabled = reaper.TrackFX_GetEnabled(tr, f)
      local wet_idx = reaper.TrackFX_GetParamFromIdent(tr, f, ":wet")
      local wet_val = nil
      if wet_idx >= 0 then
        wet_val = reaper.TrackFX_GetParamNormalized(tr, f, wet_idx)
      end
      local total_param_count = reaper.TrackFX_GetNumParams(tr, f)

      hash_update(h, "fx")
      hash_update(h, fx_guid)
      hash_update(h, fx_name)
      hash_update(h, fx_enabled and "1" or "0")
      hash_update(h, wet_val ~= nil and round4(wet_val) or "nil")

      local fx_entry = {
        index = f,
        fx_guid = fx_guid,
        name = fx_name,
        enabled = fx_enabled,
        wet = wet_val,
        param_count = total_param_count,
      }

      local fx_matches_filter = (not opts.fx_guid_set) or (opts.fx_guid_set[fx_guid] == true)
      if opts.include_fx_params and track_matches_filter and fx_matches_filter then
        local params_arr = json.empty_array()
        local truncated = false

        for p_idx = 0, total_param_count - 1 do
          local _, p_name = reaper.TrackFX_GetParamName(tr, f, p_idx)
          local skip_empty = (not opts.include_empty_params) and is_empty_param_name(p_name)
          if not skip_empty and matches_query(p_name, opts.query_tokens) then
            if #params_arr >= opts.max_params_per_fx then
              truncated = true
              break
            end
            local val_norm = reaper.TrackFX_GetParamNormalized(tr, f, p_idx)
            local _, display_val = reaper.TrackFX_GetFormattedParamValue(tr, f, p_idx)

            hash_update(h, "p")
            hash_update(h, tostring(p_idx))
            hash_update(h, round4(val_norm))

            params_arr[#params_arr + 1] = {
              index = p_idx,
              name = p_name,
              value_norm = val_norm,
              display_value = display_val,
            }
          end
        end

        fx_entry.params = params_arr
        fx_entry.params_truncated = truncated
        fx_entry.total_param_count = total_param_count
      end

      fx_list[#fx_list + 1] = fx_entry
    end

    local track_entry = {
      track_guid = track_guid,
      index = t,
      name = track_name,
      mute = mute,
      solo = solo,
      solo_mode = solo_mode,
      volume_linear = vol_lin,
      volume_db = vol_db,
      pan = pan,
      folder_depth = folder_depth,
      rec_arm = rec_arm,
      sends = sends,
      fx = fx_list,
    }

    if opts.include_items then
      local items = json.empty_array()
      local item_count = reaper.CountTrackMediaItems(tr)
      local limit = math.min(item_count, opts.max_items_per_track)
      for i = 0, limit - 1 do
        local item = reaper.GetTrackMediaItem(tr, i)
        if item then
          items[#items + 1] = build_item_summary(item, track_guid)
        end
      end
      track_entry.items = items
      track_entry.item_count = item_count
      track_entry.items_truncated = (item_count > limit)
    end

    tracks[#tracks + 1] = track_entry
  end

  local snapshot = {
    state_hash = hash_hex(h),
    project = {
      project_path = proj_path or "",
      is_dirty = is_dirty,
      bpm = bpm,
      timesig_num = timesig_num,
      timesig_denom = timesig_denom,
      tempo_markers = tempo_markers,
      track_count = track_count,
    },
    ui_context = collect_ui_context(),
    tracks = tracks,
  }

  return snapshot
end

function M.compute_state_hash(params)
  return build_snapshot(params).state_hash
end

function M.get_state_snapshot(job)
  local params = (type(job.params) == "table") and job.params or {}
  return build_snapshot(params)
end

return M
