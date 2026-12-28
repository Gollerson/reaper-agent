-- Transactional GUID-based parameter patch handler (Phase 2).
-- Two-phase execution: Pass 1 validates every target + optimistic-lock `before`
-- value before Pass 2 writes anything. Runs inside agent_worker's atomic Undo block.

local json = require("json")
local snapshot = require("handlers.snapshot")

local M = {}

local DEFAULT_EPSILON = 1e-4

local function linear_to_db(vol)
  if type(vol) ~= "number" or vol <= 1e-7 then
    return -150.0
  end
  return 20.0 * math.log(vol, 10)
end

local function db_to_linear(db)
  if db <= -150.0 then
    return 0.0
  end
  return 10.0 ^ (db / 20.0)
end

local function format_db(db)
  if db <= -149.9 then
    return "-inf dB"
  end
  return string.format("%.2f dB", db)
end

local function format_pan(pan)
  if math.abs(pan) < 0.005 then
    return "center"
  elseif pan < 0 then
    return string.format("%d%% L", math.floor((-pan) * 100 + 0.5))
  else
    return string.format("%d%% R", math.floor(pan * 100 + 0.5))
  end
end

local function build_guid_maps()
  local tracks = {}
  local fx_by_track = {}

  local function register_track(tr, alias_key)
    if not tr then return end
    local tguid = reaper.GetTrackGUID(tr)
    local fx_map = {}
    local fx_count = reaper.TrackFX_GetCount(tr)
    for f = 0, fx_count - 1 do
      local fguid = reaper.TrackFX_GetFXGUID(tr, f)
      if fguid then
        fx_map[fguid] = f
      end
    end
    if tguid then
      tracks[tguid] = tr
      fx_by_track[tguid] = fx_map
    end
    if alias_key then
      tracks[alias_key] = tr
      fx_by_track[alias_key] = fx_map
    end
  end

  register_track(reaper.GetMasterTrack(0), "MASTER")
  local count = reaper.CountTracks(0)
  for t = 0, count - 1 do
    register_track(reaper.GetTrack(0, t), nil)
  end
  return tracks, fx_by_track
end

local function resolve_send_index(tr, patch)
  if patch.send_index ~= nil then
    local idx = tonumber(patch.send_index)
    if not idx or idx ~= math.floor(idx) or idx < 0 then
      return nil, "invalid send_index"
    end
    if idx >= reaper.GetTrackNumSends(tr, 0) then
      return nil, string.format("send_index %d out of range", idx)
    end
    return idx, nil
  end
  if type(patch.dest_track_guid) == "string" and patch.dest_track_guid ~= "" then
    local send_count = reaper.GetTrackNumSends(tr, 0)
    for s = 0, send_count - 1 do
      local dest_tr = reaper.GetTrackSendInfo_Value(tr, 0, s, "P_DESTTRACK")
      if dest_tr and reaper.GetTrackGUID(dest_tr) == patch.dest_track_guid then
        return s, nil
      end
    end
    return nil, "no send found targeting dest_track_guid " .. patch.dest_track_guid
  end
  return nil, "missing send_index or dest_track_guid"
end

local function check_number_range(val, min_v, max_v, label)
  if type(val) ~= "number" or val ~= val then
    return string.format("%s must be a valid number", label)
  end
  if val < min_v or val > max_v then
    return string.format("%s=%.6f out of range [%.2f, %.2f]", label, val, min_v, max_v)
  end
  return nil
end

local function resolve_and_validate_patch(idx, patch, tracks, fx_by_track, epsilon)
  local prefix = string.format("patch[%d]", idx)
  if type(patch) ~= "table" then
    return nil, prefix .. ": patch entry must be an object"
  end

  local ptype = tostring(patch.type or "")
  local track_guid = tostring(patch.track_guid or "")
  local tr = tracks[track_guid]
  if not tr then
    return nil, string.format("%s: track_guid not found: '%s'", prefix, track_guid)
  end

  if ptype == "fx_param" then
    local fx_guid = tostring(patch.fx_guid or "")
    local fx_idx = fx_by_track[track_guid] and fx_by_track[track_guid][fx_guid]
    if fx_idx == nil then
      return nil, string.format("%s: fx_guid not found on track: '%s'", prefix, fx_guid)
    end
    local param_index = tonumber(patch.param_index)
    local total = reaper.TrackFX_GetNumParams(tr, fx_idx)
    if not param_index or param_index ~= math.floor(param_index) or param_index < 0 or param_index >= total then
      return nil, string.format("%s: invalid param_index %s (FX has %d params)", prefix, tostring(patch.param_index), total)
    end
    local before = (patch.before_norm ~= nil) and patch.before_norm or patch.before
    local after = (patch.after_norm ~= nil) and patch.after_norm or patch.after
    local rerr = check_number_range(before, 0.0, 1.0, "before_norm") or check_number_range(after, 0.0, 1.0, "after_norm")
    if rerr then
      return nil, prefix .. ": " .. rerr
    end
    local cur = reaper.TrackFX_GetParamNormalized(tr, fx_idx, param_index)
    if math.abs(cur - before) > epsilon then
      return nil, string.format(
        "%s: optimistic-lock mismatch on fx_param %d (expected %.6f, actual %.6f, eps=%.6f)",
        prefix, param_index, before, cur, epsilon
      )
    end
    return {
      index = idx,
      type = ptype,
      track_guid = track_guid,
      fx_guid = fx_guid,
      tr = tr,
      fx_idx = fx_idx,
      param_index = param_index,
      after = after,
    }, nil

  elseif ptype == "fx_meta" then
    local fx_guid = tostring(patch.fx_guid or "")
    local fx_idx = fx_by_track[track_guid] and fx_by_track[track_guid][fx_guid]
    if fx_idx == nil then
      return nil, string.format("%s: fx_guid not found on track: '%s'", prefix, fx_guid)
    end
    local field = tostring(patch.field or "")
    local before = patch.before
    local after = patch.after
    if field == "enabled" then
      if type(before) ~= "boolean" or type(after) ~= "boolean" then
        return nil, prefix .. ": fx_meta.enabled requires boolean before and after"
      end
      local cur = reaper.TrackFX_GetEnabled(tr, fx_idx)
      if cur ~= before then
        return nil, string.format(
          "%s: optimistic-lock mismatch on fx_meta.enabled (expected %s, actual %s)",
          prefix, tostring(before), tostring(cur)
        )
      end
      return {
        index = idx,
        type = ptype,
        track_guid = track_guid,
        fx_guid = fx_guid,
        field = field,
        tr = tr,
        fx_idx = fx_idx,
        after = after,
      }, nil
    elseif field == "wet" then
      local wet_idx = reaper.TrackFX_GetParamFromIdent(tr, fx_idx, ":wet")
      if wet_idx < 0 then
        return nil, prefix .. ": FX does not expose a :wet parameter"
      end
      local rerr = check_number_range(before, 0.0, 1.0, "before") or check_number_range(after, 0.0, 1.0, "after")
      if rerr then
        return nil, prefix .. ": " .. rerr
      end
      local cur = reaper.TrackFX_GetParamNormalized(tr, fx_idx, wet_idx)
      if math.abs(cur - before) > epsilon then
        return nil, string.format(
          "%s: optimistic-lock mismatch on fx_meta.wet (expected %.6f, actual %.6f, eps=%.6f)",
          prefix, before, cur, epsilon
        )
      end
      return {
        index = idx,
        type = ptype,
        track_guid = track_guid,
        fx_guid = fx_guid,
        field = field,
        tr = tr,
        fx_idx = fx_idx,
        wet_idx = wet_idx,
        after = after,
      }, nil
    else
      return nil, string.format("%s: unsupported fx_meta field '%s'", prefix, field)
    end

  elseif ptype == "track_param" then
    local field = tostring(patch.field or "")
    local before = patch.before
    local after = patch.after
    if field == "volume" then
      local rerr = check_number_range(before, 0.0, 4.0, "before") or check_number_range(after, 0.0, 4.0, "after")
      if rerr then
        return nil, prefix .. ": " .. rerr
      end
      local cur = reaper.GetMediaTrackInfo_Value(tr, "D_VOL")
      if math.abs(cur - before) > epsilon then
        return nil, string.format(
          "%s: optimistic-lock mismatch on track_param.volume (expected %.6f, actual %.6f)",
          prefix, before, cur
        )
      end
    elseif field == "volume_db" then
      local rerr = check_number_range(before, -150.0, 12.0, "before") or check_number_range(after, -150.0, 12.0, "after")
      if rerr then
        return nil, prefix .. ": " .. rerr
      end
      local cur_db = linear_to_db(reaper.GetMediaTrackInfo_Value(tr, "D_VOL"))
      local db_tol = math.max(epsilon, 0.05)
      if math.abs(cur_db - before) > db_tol then
        return nil, string.format(
          "%s: optimistic-lock mismatch on track_param.volume_db (expected %.3f dB, actual %.3f dB, tol=%.3f)",
          prefix, before, cur_db, db_tol
        )
      end
    elseif field == "pan" then
      local rerr = check_number_range(before, -1.0, 1.0, "before") or check_number_range(after, -1.0, 1.0, "after")
      if rerr then
        return nil, prefix .. ": " .. rerr
      end
      local cur = reaper.GetMediaTrackInfo_Value(tr, "D_PAN")
      if math.abs(cur - before) > epsilon then
        return nil, string.format(
          "%s: optimistic-lock mismatch on track_param.pan (expected %.6f, actual %.6f)",
          prefix, before, cur
        )
      end
    elseif field == "mute" then
      if type(before) ~= "boolean" or type(after) ~= "boolean" then
        return nil, prefix .. ": track_param.mute requires boolean before and after"
      end
      local cur = (reaper.GetMediaTrackInfo_Value(tr, "B_MUTE") == 1)
      if cur ~= before then
        return nil, string.format(
          "%s: optimistic-lock mismatch on track_param.mute (expected %s, actual %s)",
          prefix, tostring(before), tostring(cur)
        )
      end
    elseif field == "solo" then
      if type(before) ~= "boolean" or type(after) ~= "boolean" then
        return nil, prefix .. ": track_param.solo requires boolean before and after"
      end
      local cur = (reaper.GetMediaTrackInfo_Value(tr, "I_SOLO") > 0)
      if cur ~= before then
        return nil, string.format(
          "%s: optimistic-lock mismatch on track_param.solo (expected %s, actual %s)",
          prefix, tostring(before), tostring(cur)
        )
      end
    elseif field == "name" then
      if type(before) ~= "string" or type(after) ~= "string" then
        return nil, prefix .. ": track_param.name requires string before and after"
      end
      local _, cur = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
      if cur ~= before then
        return nil, string.format(
          "%s: optimistic-lock mismatch on track_param.name (expected '%s', actual '%s')",
          prefix, before, cur
        )
      end
    else
      return nil, string.format("%s: unsupported track_param field '%s'", prefix, field)
    end
    return {
      index = idx,
      type = ptype,
      track_guid = track_guid,
      field = field,
      tr = tr,
      after = after,
    }, nil

  elseif ptype == "track_delete" then
    local _, cur_name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
    if patch.before_name ~= nil and tostring(patch.before_name) ~= cur_name then
      return nil, string.format(
        "%s: optimistic-lock mismatch on track_delete.before_name (expected '%s', actual '%s')",
        prefix, tostring(patch.before_name), cur_name
      )
    end
    return {
      index = idx,
      type = ptype,
      track_guid = track_guid,
      tr = tr,
      deleted_name = cur_name,
    }, nil

  elseif ptype == "send_param" then
    local send_idx, serr = resolve_send_index(tr, patch)
    if serr then
      return nil, prefix .. ": " .. serr
    end
    local field = tostring(patch.field or "")
    local before = patch.before
    local after = patch.after
    if field == "volume" then
      local rerr = check_number_range(before, 0.0, 4.0, "before") or check_number_range(after, 0.0, 4.0, "after")
      if rerr then
        return nil, prefix .. ": " .. rerr
      end
      local cur = reaper.GetTrackSendInfo_Value(tr, 0, send_idx, "D_VOL")
      if math.abs(cur - before) > epsilon then
        return nil, string.format(
          "%s: optimistic-lock mismatch on send_param.volume (expected %.6f, actual %.6f)",
          prefix, before, cur
        )
      end
    elseif field == "volume_db" then
      local rerr = check_number_range(before, -150.0, 12.0, "before") or check_number_range(after, -150.0, 12.0, "after")
      if rerr then
        return nil, prefix .. ": " .. rerr
      end
      local cur_db = linear_to_db(reaper.GetTrackSendInfo_Value(tr, 0, send_idx, "D_VOL"))
      local db_tol = math.max(epsilon, 0.05)
      if math.abs(cur_db - before) > db_tol then
        return nil, string.format(
          "%s: optimistic-lock mismatch on send_param.volume_db (expected %.3f dB, actual %.3f dB, tol=%.3f)",
          prefix, before, cur_db, db_tol
        )
      end
    elseif field == "mute" then
      if type(before) ~= "boolean" or type(after) ~= "boolean" then
        return nil, prefix .. ": send_param.mute requires boolean before and after"
      end
      local cur = (reaper.GetTrackSendInfo_Value(tr, 0, send_idx, "B_MUTE") == 1)
      if cur ~= before then
        return nil, string.format(
          "%s: optimistic-lock mismatch on send_param.mute (expected %s, actual %s)",
          prefix, tostring(before), tostring(cur)
        )
      end
    else
      return nil, string.format("%s: unsupported send_param field '%s'", prefix, field)
    end
    return {
      index = idx,
      type = ptype,
      track_guid = track_guid,
      send_index = send_idx,
      field = field,
      tr = tr,
      after = after,
    }, nil

  elseif ptype == "fx_add" then
    local fx_name = tostring(patch.fx_name or ""):match("^%s*(.-)%s*$")
    if not fx_name or fx_name == "" then
      return nil, prefix .. ": fx_add requires a non-empty 'fx_name' string"
    end
    local position = nil
    if patch.position ~= nil then
      local pos = tonumber(patch.position)
      if not pos or pos ~= math.floor(pos) or pos < 0 then
        return nil, prefix .. ": fx_add 'position' must be a non-negative integer"
      end
      position = pos
    end
    return {
      index = idx,
      type = ptype,
      track_guid = track_guid,
      tr = tr,
      fx_name = fx_name,
      position = position,
      skip_if_exists = (patch.skip_if_exists == true),
    }, nil

  elseif ptype == "envelope_points" then
    local target = tostring(patch.target or "")
    if target ~= "track_volume" and target ~= "track_pan" and target ~= "fx_param" then
      return nil, string.format(
        "%s: envelope_points 'target' must be 'track_volume', 'track_pan', or 'fx_param' (got '%s')",
        prefix, target
      )
    end
    local fx_guid, fx_idx, param_index = nil, nil, nil
    if target == "fx_param" then
      fx_guid = tostring(patch.fx_guid or "")
      fx_idx = fx_by_track[track_guid] and fx_by_track[track_guid][fx_guid]
      if fx_idx == nil then
        return nil, string.format("%s: fx_guid not found on track: '%s'", prefix, fx_guid)
      end
      param_index = tonumber(patch.param_index)
      local total = reaper.TrackFX_GetNumParams(tr, fx_idx)
      if not param_index or param_index ~= math.floor(param_index) or param_index < 0 or param_index >= total then
        return nil, string.format("%s: invalid param_index %s (FX has %d params)", prefix, tostring(patch.param_index), total)
      end
    end
    local raw_pts = patch.points
    if type(raw_pts) ~= "table" or #raw_pts == 0 then
      return nil, prefix .. ": envelope_points requires a non-empty 'points' array"
    end
    local validated_pts = {}
    for pi = 1, #raw_pts do
      local pt = raw_pts[pi]
      if type(pt) ~= "table" then
        return nil, string.format("%s.points[%d]: must be an object", prefix, pi - 1)
      end
      local t_sec = tonumber(pt.time_sec)
      if not t_sec or t_sec ~= t_sec or t_sec < 0 then
        return nil, string.format("%s.points[%d]: 'time_sec' must be >= 0", prefix, pi - 1)
      end
      local val = nil
      local is_db = false
      if target == "track_volume" then
        if pt.value_db ~= nil then
          local rerr = check_number_range(pt.value_db, -150.0, 12.0, "value_db")
          if rerr then return nil, string.format("%s.points[%d]: %s", prefix, pi - 1, rerr) end
          val = pt.value_db
          is_db = true
        else
          local rerr = check_number_range(pt.value, 0.0, 4.0, "value")
          if rerr then return nil, string.format("%s.points[%d]: %s", prefix, pi - 1, rerr) end
          val = pt.value
        end
      elseif target == "track_pan" then
        local rerr = check_number_range(pt.value, -1.0, 1.0, "value")
        if rerr then return nil, string.format("%s.points[%d]: %s", prefix, pi - 1, rerr) end
        val = pt.value
      else -- fx_param
        local v_in = (pt.value_norm ~= nil) and pt.value_norm or pt.value
        local rerr = check_number_range(v_in, 0.0, 1.0, "value")
        if rerr then return nil, string.format("%s.points[%d]: %s", prefix, pi - 1, rerr) end
        val = v_in
      end
      local shape = tonumber(pt.shape) or 0
      if shape < 0 or shape > 5 or shape ~= math.floor(shape) then
        shape = 0
      end
      local tension = tonumber(pt.tension) or 0.0
      if tension < -1.0 then tension = -1.0 elseif tension > 1.0 then tension = 1.0 end
      validated_pts[#validated_pts + 1] = {
        time_sec = t_sec,
        value = val,
        is_db = is_db,
        shape = shape,
        tension = tension,
      }
    end
    return {
      index = idx,
      type = ptype,
      track_guid = track_guid,
      tr = tr,
      target = target,
      fx_guid = fx_guid,
      fx_idx = fx_idx,
      param_index = param_index,
      points = validated_pts,
      clear_range = (patch.clear_range ~= false),
    }, nil

  else
    return nil, string.format("%s: unsupported patch type '%s'", prefix, ptype)
  end
end

local function apply_validated_patch(item)
  if item.type == "fx_param" then
    reaper.TrackFX_SetParamNormalized(item.tr, item.fx_idx, item.param_index, item.after)
    local actual_norm = reaper.TrackFX_GetParamNormalized(item.tr, item.fx_idx, item.param_index)
    local _, actual_display = reaper.TrackFX_GetFormattedParamValue(item.tr, item.fx_idx, item.param_index)
    local _, param_name = reaper.TrackFX_GetParamName(item.tr, item.fx_idx, item.param_index)
    return {
      index = item.index,
      type = item.type,
      track_guid = item.track_guid,
      fx_guid = item.fx_guid,
      param_index = item.param_index,
      param_name = param_name,
      actual_norm = actual_norm,
      actual_value = actual_norm,
      actual_display = actual_display,
    }

  elseif item.type == "fx_meta" then
    if item.field == "enabled" then
      reaper.TrackFX_SetEnabled(item.tr, item.fx_idx, item.after)
      local actual = reaper.TrackFX_GetEnabled(item.tr, item.fx_idx)
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        fx_guid = item.fx_guid,
        field = item.field,
        actual_value = actual,
        actual_display = actual and "enabled" or "bypassed",
      }
    else
      reaper.TrackFX_SetParamNormalized(item.tr, item.fx_idx, item.wet_idx, item.after)
      local actual = reaper.TrackFX_GetParamNormalized(item.tr, item.fx_idx, item.wet_idx)
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        fx_guid = item.fx_guid,
        field = item.field,
        actual_norm = actual,
        actual_value = actual,
        actual_display = string.format("%d%% wet", math.floor(actual * 100 + 0.5)),
      }
    end

  elseif item.type == "track_param" then
    if item.field == "volume" then
      reaper.SetMediaTrackInfo_Value(item.tr, "D_VOL", item.after)
      local actual = reaper.GetMediaTrackInfo_Value(item.tr, "D_VOL")
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        field = item.field,
        actual_value = actual,
        actual_display = format_db(linear_to_db(actual)),
      }
    elseif item.field == "volume_db" then
      reaper.SetMediaTrackInfo_Value(item.tr, "D_VOL", db_to_linear(item.after))
      local actual_db = linear_to_db(reaper.GetMediaTrackInfo_Value(item.tr, "D_VOL"))
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        field = item.field,
        actual_value = actual_db,
        actual_display = format_db(actual_db),
      }
    elseif item.field == "pan" then
      reaper.SetMediaTrackInfo_Value(item.tr, "D_PAN", item.after)
      local actual = reaper.GetMediaTrackInfo_Value(item.tr, "D_PAN")
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        field = item.field,
        actual_value = actual,
        actual_display = format_pan(actual),
      }
    elseif item.field == "mute" then
      reaper.SetMediaTrackInfo_Value(item.tr, "B_MUTE", item.after and 1 or 0)
      local actual = (reaper.GetMediaTrackInfo_Value(item.tr, "B_MUTE") == 1)
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        field = item.field,
        actual_value = actual,
        actual_display = actual and "muted" or "unmuted",
      }
    elseif item.field == "solo" then
      reaper.SetMediaTrackInfo_Value(item.tr, "I_SOLO", item.after and 1 or 0)
      local actual = (reaper.GetMediaTrackInfo_Value(item.tr, "I_SOLO") > 0)
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        field = item.field,
        actual_value = actual,
        actual_display = actual and "soloed" or "unsoloed",
      }
    else -- name
      reaper.GetSetMediaTrackInfo_String(item.tr, "P_NAME", item.after, true)
      local _, actual = reaper.GetSetMediaTrackInfo_String(item.tr, "P_NAME", "", false)
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        field = item.field,
        actual_value = actual,
        actual_display = actual,
      }
    end

  elseif item.type == "track_delete" then
    if reaper.ValidatePtr2(0, item.tr, "MediaTrack*") then
      reaper.DeleteTrack(item.tr)
    end
    return {
      index = item.index,
      type = item.type,
      track_guid = item.track_guid,
      deleted_name = item.deleted_name,
      actual_value = true,
      actual_display = "deleted track '" .. tostring(item.deleted_name) .. "'",
    }

  elseif item.type == "send_param" then
    if item.field == "volume" then
      reaper.SetTrackSendInfo_Value(item.tr, 0, item.send_index, "D_VOL", item.after)
      local actual = reaper.GetTrackSendInfo_Value(item.tr, 0, item.send_index, "D_VOL")
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        send_index = item.send_index,
        field = item.field,
        actual_value = actual,
        actual_display = format_db(linear_to_db(actual)),
      }
    elseif item.field == "volume_db" then
      reaper.SetTrackSendInfo_Value(item.tr, 0, item.send_index, "D_VOL", db_to_linear(item.after))
      local actual_db = linear_to_db(reaper.GetTrackSendInfo_Value(item.tr, 0, item.send_index, "D_VOL"))
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        send_index = item.send_index,
        field = item.field,
        actual_value = actual_db,
        actual_display = format_db(actual_db),
      }
    else -- mute
      reaper.SetTrackSendInfo_Value(item.tr, 0, item.send_index, "B_MUTE", item.after and 1 or 0)
      local actual = (reaper.GetTrackSendInfo_Value(item.tr, 0, item.send_index, "B_MUTE") == 1)
      return {
        index = item.index,
        type = item.type,
        track_guid = item.track_guid,
        send_index = item.send_index,
        field = item.field,
        actual_value = actual,
        actual_display = actual and "muted" or "unmuted",
      }
    end

  elseif item.type == "fx_add" then
    local instantiate = -1
    if item.skip_if_exists then
      instantiate = 1
    elseif item.position ~= nil then
      instantiate = -1000 - item.position
    end
    local fx_idx = reaper.TrackFX_AddByName(item.tr, item.fx_name, false, instantiate)
    if fx_idx < 0 then
      error(string.format("FX_NOT_FOUND: could not add FX '%s' on track '%s'", item.fx_name, item.track_guid))
    end
    local fx_guid = reaper.TrackFX_GetFXGUID(item.tr, fx_idx) or ""
    local _, actual_name = reaper.TrackFX_GetFXName(item.tr, fx_idx)
    return {
      index = item.index,
      type = item.type,
      track_guid = item.track_guid,
      fx_index = fx_idx,
      fx_guid = fx_guid,
      fx_name = actual_name,
      actual_value = fx_guid,
      actual_display = "added " .. tostring(actual_name),
    }

  elseif item.type == "envelope_points" then
    local env = nil
    local created_new_env = false
    local prior_fader_db = nil
    if item.target == "track_volume" then
      prior_fader_db = linear_to_db(reaper.GetMediaTrackInfo_Value(item.tr, "D_VOL"))
    end
    if item.target == "fx_param" then
      env = reaper.GetFXEnvelope(item.tr, item.fx_idx, item.param_index, true)
    else
      local env_name = (item.target == "track_volume") and "Volume" or "Pan"
      env = reaper.GetTrackEnvelopeByName(item.tr, env_name)
      if not env then
        created_new_env = true
        -- Save track selection, select only target track, toggle envelope visible to create it
        local saved_sel = {}
        local total = reaper.CountTracks(0)
        for t = 0, total - 1 do
          local tr_i = reaper.GetTrack(0, t)
          if tr_i and reaper.IsTrackSelected(tr_i) then
            saved_sel[#saved_sel + 1] = tr_i
          end
          if tr_i then
            reaper.SetTrackSelected(tr_i, tr_i == item.tr)
          end
        end
        local action_id = (item.target == "track_volume") and 40406 or 40407
        reaper.Main_OnCommand(action_id, 0)
        for t = 0, total - 1 do
          local tr_i = reaper.GetTrack(0, t)
          if tr_i then
            reaper.SetTrackSelected(tr_i, false)
          end
        end
        for s_i = 1, #saved_sel do
          if reaper.ValidatePtr2(0, saved_sel[s_i], "MediaTrack*") then
            reaper.SetTrackSelected(saved_sel[s_i], true)
          end
        end
        env = reaper.GetTrackEnvelopeByName(item.tr, env_name)
      end
    end

    if not env then
      error("ENVELOPE_ERROR: could not create/open envelope '" .. tostring(item.target) .. "'")
    end

    local t_min = item.points[1].time_sec
    local t_max = item.points[1].time_sec
    for i = 2, #item.points do
      if item.points[i].time_sec < t_min then t_min = item.points[i].time_sec end
      if item.points[i].time_sec > t_max then t_max = item.points[i].time_sec end
    end

    if item.clear_range then
      reaper.DeleteEnvelopePointRange(env, math.max(0.0, t_min - 0.001), t_max + 0.001)
    end

    local scale_mode = (item.target == "track_volume") and reaper.GetEnvelopeScalingMode(env) or 0
    for i = 1, #item.points do
      local pt = item.points[i]
      local raw_val = pt.value
      if item.target == "track_volume" then
        local lin = pt.is_db and db_to_linear(pt.value) or pt.value
        raw_val = reaper.ScaleToEnvelopeMode(scale_mode, lin)
      elseif item.target == "track_pan" then
        -- REAPER Pan envelope is inverted (+1 = Left, -1 = Right) vs D_PAN (-1 = Left, +1 = Right)
        raw_val = -pt.value
      end
      reaper.InsertEnvelopePoint(env, pt.time_sec, raw_val, pt.shape, pt.tension, false, true)
    end
    reaper.Envelope_SortPoints(env)

    local env_result = {
      index = item.index,
      type = item.type,
      track_guid = item.track_guid,
      target = item.target,
      fx_guid = item.fx_guid,
      param_index = item.param_index,
      points_written = #item.points,
      start_sec = t_min,
      end_sec = t_max,
      actual_value = #item.points,
      actual_display = string.format("%d envelope point(s) [%.2f-%.2fs]", #item.points, t_min, t_max),
    }
    if item.target == "track_volume" then
      local cur_fader_db = linear_to_db(reaper.GetMediaTrackInfo_Value(item.tr, "D_VOL"))
      env_result.prior_fader_db = prior_fader_db
      env_result.current_fader_db = cur_fader_db
      if created_new_env then
        env_result.note = string.format(
          "REAPER moved track fader from %.2f dB to %.2f dB on Volume envelope creation; envelope points represent absolute track dB.",
          prior_fader_db or 0.0,
          cur_fader_db or 0.0
        )
      end
    end
    return env_result
  end
end

function M.apply_param_patch(job)
  local params = (type(job.params) == "table") and job.params or {}
  local patches = params.patches
  if type(patches) ~= "table" or #patches == 0 then
    error("INVALID_PARAMS: 'patches' must be a non-empty array")
  end

  local epsilon = tonumber(params.epsilon) or DEFAULT_EPSILON
  if epsilon < 0 then
    error("INVALID_PARAMS: 'epsilon' must be >= 0")
  end

  if params.expected_state_hash ~= nil then
    local scope = (type(params.hash_scope) == "table") and params.hash_scope or {}
    local current_hash = snapshot.compute_state_hash(scope)
    if current_hash ~= tostring(params.expected_state_hash) then
      error(string.format(
        "STATE_HASH_MISMATCH: expected '%s', got '%s'",
        tostring(params.expected_state_hash),
        current_hash
      ))
    end
  end

  local tracks, fx_by_track = build_guid_maps()

  -- Pass 1: resolve & validate every patch before touching REAPER state.
  local validated = {}
  local errors = {}
  for i = 1, #patches do
    local entry, err = resolve_and_validate_patch(i - 1, patches[i], tracks, fx_by_track, epsilon)
    if err then
      errors[#errors + 1] = err
    else
      validated[#validated + 1] = entry
    end
  end

  if #errors > 0 then
    error("PREFLIGHT_CONFLICT: " .. table.concat(errors, "; "))
  end

  -- Pass 2: apply all validated patches atomically (wrapped in Undo block by agent_worker).
  local results = json.empty_array()
  for i = 1, #validated do
    results[#results + 1] = apply_validated_patch(validated[i])
  end

  return {
    applied_count = #results,
    results = results,
  }
end

return M
