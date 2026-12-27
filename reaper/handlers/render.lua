-- Non-destructive REAPER audio render handler (Phase 3).
-- Uses Action 42230 (Render project using most recent settings, auto-close dialog)
-- and guarantees full restoration of every RENDER_* setting, track selection,
-- and temporary FX bypass state inside an xpcall cleanup block.

local M = {}

local ACTION_RENDER_AUTOCLOSE = 42230
local DEFAULT_MAX_DURATION_SEC = 30.0
local DEFAULT_SAMPLE_RATE = 48000
-- REAPER RENDER_FORMAT for 32-bit IEEE float WAV ("evaw\x20\x00" base64)
-- Preserves >0 dBFS overs accurately for True Peak / clipping analysis.
local WAV_32FP_FORMAT_B64 = "ZXZhdyAA"

local NUMERIC_RENDER_KEYS = {
  "RENDER_SETTINGS",
  "RENDER_BOUNDSFLAG",
  "RENDER_STARTPOS",
  "RENDER_ENDPOS",
  "RENDER_CHANNELS",
  "RENDER_SRATE",
  "RENDER_ADDTOPROJ",
  "RENDER_TAILFLAG",
  "RENDER_NORMALIZE",
  "RENDER_DITHER",
  "RENDER_FADEIN",
  "RENDER_FADEOUT",
}

local STRING_RENDER_KEYS = {
  "RENDER_FILE",
  "RENDER_PATTERN",
  "RENDER_FORMAT",
}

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

local function snapshot_render_state(target_tr)
  local saved = {
    nums = {},
    strs = {},
    selected_tracks = {},
    fx_enabled = nil,
    target_tr = target_tr,
  }

  for i = 1, #NUMERIC_RENDER_KEYS do
    local k = NUMERIC_RENDER_KEYS[i]
    saved.nums[k] = reaper.GetSetProjectInfo(0, k, 0, false)
  end

  for i = 1, #STRING_RENDER_KEYS do
    local k = STRING_RENDER_KEYS[i]
    local _, val = reaper.GetSetProjectInfo_String(0, k, "", false)
    saved.strs[k] = val or ""
  end

  local sel_count = reaper.CountSelectedTracks(0)
  for i = 0, sel_count - 1 do
    local tr = reaper.GetSelectedTrack(0, i)
    if tr then
      saved.selected_tracks[#saved.selected_tracks + 1] = tr
    end
  end

  if target_tr then
    local fx_states = {}
    local fx_count = reaper.TrackFX_GetCount(target_tr)
    for f = 0, fx_count - 1 do
      fx_states[f] = reaper.TrackFX_GetEnabled(target_tr, f)
    end
    saved.fx_enabled = fx_states
  end

  return saved
end

local function restore_render_state(saved)
  if not saved then
    return
  end

  for i = 1, #NUMERIC_RENDER_KEYS do
    local k = NUMERIC_RENDER_KEYS[i]
    if saved.nums[k] ~= nil then
      reaper.GetSetProjectInfo(0, k, saved.nums[k], true)
    end
  end

  for i = 1, #STRING_RENDER_KEYS do
    local k = STRING_RENDER_KEYS[i]
    if saved.strs[k] ~= nil then
      reaper.GetSetProjectInfo_String(0, k, saved.strs[k], true)
    end
  end

  -- Restore track selection
  local total = reaper.CountTracks(0)
  for t = 0, total - 1 do
    local tr = reaper.GetTrack(0, t)
    if tr then
      reaper.SetTrackSelected(tr, false)
    end
  end
  for i = 1, #saved.selected_tracks do
    local tr = saved.selected_tracks[i]
    if tr and reaper.ValidatePtr2(0, tr, "MediaTrack*") then
      reaper.SetTrackSelected(tr, true)
    end
  end

  -- Restore FX enabled states if captured
  if saved.target_tr and saved.fx_enabled and reaper.ValidatePtr2(0, saved.target_tr, "MediaTrack*") then
    local fx_count = reaper.TrackFX_GetCount(saved.target_tr)
    for f = 0, fx_count - 1 do
      if saved.fx_enabled[f] ~= nil then
        reaper.TrackFX_SetEnabled(saved.target_tr, f, saved.fx_enabled[f])
      end
    end
  end

  reaper.UpdateArrange()
end

local function select_only_track(target_tr)
  local total = reaper.CountTracks(0)
  for t = 0, total - 1 do
    local tr = reaper.GetTrack(0, t)
    if tr then
      reaper.SetTrackSelected(tr, tr == target_tr)
    end
  end
end

local function set_track_fx_bypassed(target_tr, bypass)
  local fx_count = reaper.TrackFX_GetCount(target_tr)
  for f = 0, fx_count - 1 do
    reaper.TrackFX_SetEnabled(target_tr, f, not bypass)
  end
end

local function restore_track_fx_states(target_tr, fx_states)
  local fx_count = reaper.TrackFX_GetCount(target_tr)
  for f = 0, fx_count - 1 do
    if fx_states[f] ~= nil then
      reaper.TrackFX_SetEnabled(target_tr, f, fx_states[f])
    end
  end
end

local function extract_first_target_path(targets_str, fallback_path)
  if type(targets_str) == "string" and targets_str ~= "" then
    local first = targets_str:match("^([^;]+)")
    if first and first ~= "" then
      return first:gsub("\\", "/")
    end
  end
  return fallback_path:gsub("\\", "/")
end

local function execute_single_render(renders_dir, pattern, start_sec, end_sec, render_settings, sample_rate)
  reaper.GetSetProjectInfo(0, "RENDER_SETTINGS", render_settings, true)
  reaper.GetSetProjectInfo(0, "RENDER_BOUNDSFLAG", 0, true) -- custom start/end bounds
  reaper.GetSetProjectInfo(0, "RENDER_STARTPOS", start_sec, true)
  reaper.GetSetProjectInfo(0, "RENDER_ENDPOS", end_sec, true)
  reaper.GetSetProjectInfo(0, "RENDER_CHANNELS", 2, true)
  reaper.GetSetProjectInfo(0, "RENDER_SRATE", sample_rate, true)
  reaper.GetSetProjectInfo(0, "RENDER_ADDTOPROJ", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_TAILFLAG", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_NORMALIZE", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_DITHER", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_FADEIN", 0, true)
  reaper.GetSetProjectInfo(0, "RENDER_FADEOUT", 0, true)

  reaper.GetSetProjectInfo_String(0, "RENDER_FILE", renders_dir, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_PATTERN", pattern, true)
  reaper.GetSetProjectInfo_String(0, "RENDER_FORMAT", WAV_32FP_FORMAT_B64, true)

  reaper.Main_OnCommand(ACTION_RENDER_AUTOCLOSE, 0)

  local _, targets = reaper.GetSetProjectInfo_String(0, "RENDER_TARGETS", "", false)
  local fallback = renders_dir .. "/" .. pattern .. ".wav"
  local actual_path = extract_first_target_path(targets, fallback)

  if not reaper.file_exists(actual_path) then
    if reaper.file_exists(fallback) then
      actual_path = fallback
    else
      error("Render completed but output WAV was not found at '" .. actual_path .. "'")
    end
  end
  return actual_path
end

function M.make_handler(renders_dir)
  return function(job)
    local params = (type(job.params) == "table") and job.params or {}
    local render_mode = tostring(params.render_mode or "master")
    if render_mode ~= "master"
      and render_mode ~= "track_post_fx"
      and render_mode ~= "track_pre_fx"
      and render_mode ~= "track_ab"
    then
      error("INVALID_PARAMS: unsupported render_mode '" .. render_mode .. "'")
    end

    local max_dur = tonumber(params.max_duration_sec) or DEFAULT_MAX_DURATION_SEC
    if max_dur <= 0 then
      error("INVALID_PARAMS: max_duration_sec must be > 0")
    end

    local sample_rate = math.floor(tonumber(params.sample_rate) or DEFAULT_SAMPLE_RATE)
    if sample_rate < 8000 or sample_rate > 384000 then
      error("INVALID_PARAMS: sample_rate out of range [8000, 384000]")
    end

    -- Resolve time bounds: explicit start_sec/end_sec or REAPER Time Selection
    local start_sec = tonumber(params.start_sec)
    local end_sec = tonumber(params.end_sec)
    if start_sec == nil or end_sec == nil then
      local ts_start, ts_end = reaper.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
      if ts_end <= ts_start then
        error("INVALID_PARAMS: no active Time Selection in REAPER and start_sec/end_sec not provided")
      end
      if start_sec == nil then
        start_sec = ts_start
      end
      if end_sec == nil then
        end_sec = ts_end
      end
    end

    if start_sec < 0 or end_sec <= start_sec then
      error(string.format("INVALID_PARAMS: invalid bounds [%.3f, %.3f]", start_sec, end_sec))
    end

    local clipped_to_max = false
    if (end_sec - start_sec) > max_dur then
      end_sec = start_sec + max_dur
      clipped_to_max = true
    end

    local target_tr = nil
    local track_guid = params.track_guid
    if render_mode ~= "master" then
      if type(track_guid) ~= "string" or track_guid == "" then
        error("INVALID_PARAMS: track_guid is required for render_mode '" .. render_mode .. "'")
      end
      target_tr = find_track_by_guid(track_guid)
      if not target_tr then
        error("INVALID_PARAMS: track_guid not found: '" .. track_guid .. "'")
      end
    end

    local render_id = tostring(params.render_id or job.job_id or ("render_" .. tostring(os.time())))
    render_id = render_id:gsub("[^%w%-_]", "_")
    reaper.RecursiveCreateDirectory(renders_dir, 0)

    local saved = snapshot_render_state(target_tr)
    local ok, result_or_err = xpcall(function()
      if render_mode == "master" then
        local wav_path = execute_single_render(
          renders_dir, render_id .. "_master", start_sec, end_sec, 0, sample_rate
        )
        return {
          render_mode = render_mode,
          render_id = render_id .. "_master",
          wav_path = wav_path,
          start_sec = start_sec,
          end_sec = end_sec,
          duration_sec = end_sec - start_sec,
          clipped_to_max_duration = clipped_to_max,
          sample_rate = sample_rate,
        }
      elseif render_mode == "track_post_fx" then
        select_only_track(target_tr)
        local wav_path = execute_single_render(
          renders_dir, render_id .. "_post", start_sec, end_sec, 3, sample_rate
        )
        return {
          render_mode = render_mode,
          render_id = render_id .. "_post",
          track_guid = track_guid,
          wav_path = wav_path,
          start_sec = start_sec,
          end_sec = end_sec,
          duration_sec = end_sec - start_sec,
          clipped_to_max_duration = clipped_to_max,
          sample_rate = sample_rate,
        }
      elseif render_mode == "track_pre_fx" then
        select_only_track(target_tr)
        set_track_fx_bypassed(target_tr, true)
        local wav_path = execute_single_render(
          renders_dir, render_id .. "_pre", start_sec, end_sec, 3, sample_rate
        )
        return {
          render_mode = render_mode,
          render_id = render_id .. "_pre",
          track_guid = track_guid,
          wav_path = wav_path,
          start_sec = start_sec,
          end_sec = end_sec,
          duration_sec = end_sec - start_sec,
          clipped_to_max_duration = clipped_to_max,
          sample_rate = sample_rate,
        }
      else -- track_ab: render both pre_fx and post_fx back-to-back
        select_only_track(target_tr)
        set_track_fx_bypassed(target_tr, true)
        local pre_path = execute_single_render(
          renders_dir, render_id .. "_pre", start_sec, end_sec, 3, sample_rate
        )
        restore_track_fx_states(target_tr, saved.fx_enabled)
        local post_path = execute_single_render(
          renders_dir, render_id .. "_post", start_sec, end_sec, 3, sample_rate
        )
        return {
          render_mode = render_mode,
          track_guid = track_guid,
          pre_render_id = render_id .. "_pre",
          post_render_id = render_id .. "_post",
          pre_wav_path = pre_path,
          post_wav_path = post_path,
          start_sec = start_sec,
          end_sec = end_sec,
          duration_sec = end_sec - start_sec,
          clipped_to_max_duration = clipped_to_max,
          sample_rate = sample_rate,
        }
      end
    end, debug.traceback)

    -- Always restore user's render settings, track selection, and FX bypass states
    restore_render_state(saved)

    if not ok then
      error(result_or_err, 0)
    end
    return result_or_err
  end
end

return M
