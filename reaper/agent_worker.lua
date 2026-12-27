-- Persistent REAPER defer() worker for the local AI MCP bridge (Phase 1).
-- Pure built-in ReaScript API (no SWS dependency, no io.popen).

local _, script_path, section_id, cmd_id = reaper.get_action_context()
script_path = (script_path or ""):gsub("\\", "/")

local reaper_dir = script_path:match("^(.*)/[^/]+$")
if not reaper_dir or reaper_dir == "" then
  reaper.ShowConsoleMsg("[REAPER-AI] ERROR: Could not resolve script directory from get_action_context().\n")
  return
end

local root_dir = reaper_dir:match("^(.*)/[^/]+$")
if not root_dir or root_dir == "" then
  reaper.ShowConsoleMsg("[REAPER-AI] ERROR: Could not resolve repository root directory.\n")
  return
end

package.path = reaper_dir .. "/lib/?.lua;" .. reaper_dir .. "/?.lua;" .. package.path
local json = require("json")
local snapshot_handler = require("handlers.snapshot")
local patch_handler = require("handlers.patch")
local stage_midi_handler = require("handlers.stage_midi")
local midi_read_handler = require("handlers.midi_read")
local render_handler = require("handlers.render")
local session_handler = require("handlers.session")

local INBOX_DIR = root_dir .. "/ipc/inbox"
local OUTBOX_DIR = root_dir .. "/ipc/outbox"
local DEADLETTER_DIR = root_dir .. "/ipc/deadletter"
local RENDERS_DIR = root_dir .. "/renders"
local LOGS_DIR = root_dir .. "/logs"
local HEARTBEAT_PATH = root_dir .. "/ipc/heartbeat.json"
local LOG_PATH = LOGS_DIR .. "/worker.log"

local HEARTBEAT_INTERVAL_SEC = 1.5
local DEFAULT_TTL_SEC = 60
local IS_WINDOWS = reaper.GetOS():lower():find("win") ~= nil

local START_TIME = reaper.time_precise()
local LAST_HEARTBEAT_TIME = 0
local STOPPED = false

-- ---------------------------------------------------------------------------
-- Filesystem & Logging Helpers
-- ---------------------------------------------------------------------------

local function ensure_dirs()
  reaper.RecursiveCreateDirectory(INBOX_DIR, 0)
  reaper.RecursiveCreateDirectory(OUTBOX_DIR, 0)
  reaper.RecursiveCreateDirectory(DEADLETTER_DIR, 0)
  reaper.RecursiveCreateDirectory(RENDERS_DIR, 0)
  reaper.RecursiveCreateDirectory(LOGS_DIR, 0)
end

local function log_msg(level, msg)
  local line = string.format("[%s] [%s] %s\n", os.date("%Y-%m-%d %H:%M:%S"), level, tostring(msg))
  local f = io.open(LOG_PATH, "ab")
  if f then
    f:write(line)
    f:flush()
    f:close()
  end
end

local function normalize_path(p)
  if type(p) ~= "string" or p == "" then
    return ""
  end
  local norm = p:gsub("\\", "/")
  if #norm > 3 then
    norm = norm:gsub("/+$", "")
  elseif #norm == 2 and norm:sub(2, 2) == ":" then
    norm = norm .. "/"
  end
  if IS_WINDOWS then
    norm = norm:lower()
  end
  return norm
end

local function sanitize_id(id, fallback)
  local raw = tostring(id or fallback or "unknown")
  local clean = raw:gsub("[^%w%-_%.]", "_")
  clean = clean:gsub("%.%.", "_")
  if clean == "" then
    return "unknown"
  end
  return clean
end

local function read_file_bytes(path)
  local f, err = io.open(path, "rb")
  if not f then
    return nil, err
  end
  local content = f:read("*a")
  f:close()
  return content, nil
end

-- Windows-safe atomic write:
-- Writes to <target>.tmp, flushes, closes, then renames into place.
-- On Windows os.rename fails if the destination already exists, so
-- allow_overwrite=true (used ONLY for heartbeat.json) removes it first.
local function write_file_atomic(target_path, content, allow_overwrite)
  local tmp_path = target_path .. ".tmp"
  local f, open_err = io.open(tmp_path, "wb")
  if not f then
    return false, "open tmp failed: " .. tostring(open_err)
  end

  local ok_w, write_err = f:write(content)
  if not ok_w then
    f:close()
    os.remove(tmp_path)
    return false, "write tmp failed: " .. tostring(write_err)
  end

  f:flush()
  local ok_c, close_err = f:close()
  if not ok_c then
    os.remove(tmp_path)
    return false, "close tmp failed: " .. tostring(close_err)
  end

  if allow_overwrite then
    os.remove(target_path)
  end

  local ok_r, rename_err = os.rename(tmp_path, target_path)
  if not ok_r then
    os.remove(tmp_path)
    return false, "rename failed: " .. tostring(rename_err)
  end

  return true, nil
end

local function write_json_atomic(target_path, payload, allow_overwrite)
  local ok, encoded = pcall(json.encode, payload)
  if not ok then
    return false, "json.encode failed: " .. tostring(encoded)
  end
  return write_file_atomic(target_path, encoded, allow_overwrite)
end

local function get_active_project_path()
  local _, proj_path = reaper.EnumProjects(-1)
  return proj_path or ""
end

local function write_heartbeat(status)
  local active_path = get_active_project_path()
  local payload = {
    status = status,
    timestamp = os.time(),
    uptime_sec = reaper.time_precise() - START_TIME,
    reaper_version = reaper.GetAppVersion(),
    active_project_path = active_path,
    is_dirty = (reaper.IsProjectDirty(0) == 1),
    pid_hint = cmd_id,
  }
  local ok, err = write_json_atomic(HEARTBEAT_PATH, payload, true)
  if not ok then
    log_msg("ERROR", "heartbeat write failed: " .. tostring(err))
  end
end

local function write_outbox(job_id, payload)
  local out_path = OUTBOX_DIR .. "/" .. sanitize_id(job_id, "unknown") .. ".json"
  local ok, err = write_json_atomic(out_path, payload, false)
  if not ok then
    log_msg("ERROR", "outbox write failed for " .. tostring(job_id) .. ": " .. tostring(err))
  end
end

local function write_deadletter(stem, suffix, payload)
  local dl_path = DEADLETTER_DIR .. "/" .. sanitize_id(stem, "unknown") .. "." .. suffix .. ".json"
  local ok, err = write_json_atomic(dl_path, payload, false)
  if not ok then
    log_msg("ERROR", "deadletter write failed for " .. tostring(stem) .. ": " .. tostring(err))
  end
end

-- ---------------------------------------------------------------------------
-- Action Handlers
-- ---------------------------------------------------------------------------

local HANDLERS
HANDLERS = {
  ping = {
    mutating = false,
    fn = function(_job)
      return {
        reaper_version = reaper.GetAppVersion(),
        active_project_path = get_active_project_path(),
        is_dirty = (reaper.IsProjectDirty(0) == 1),
        track_count = reaper.CountTracks(0),
        undo_top = reaper.Undo_CanUndo2(0),
        worker_uptime_sec = reaper.time_precise() - START_TIME,
      }
    end,
  },

  test_create_track = {
    mutating = true,
    fn = function(job)
      local params = (type(job.params) == "table") and job.params or {}
      local name = tostring(params.name or "AI Test Track")
      local idx = reaper.CountTracks(0)
      reaper.InsertTrackAtIndex(idx, true)
      local tr = reaper.GetTrack(0, idx)
      if not tr then
        error("Failed to retrieve newly inserted track at index " .. tostring(idx))
      end
      reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", name, true)
      local _, read_name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
      local guid = reaper.GetTrackGUID(tr)
      return {
        track_index = idx,
        track_guid = guid,
        name = read_name,
      }
    end,
  },

  test_failing_mutation = {
    mutating = true,
    fn = function(_job)
      local idx = reaper.CountTracks(0)
      reaper.InsertTrackAtIndex(idx, true)
      local tr = reaper.GetTrack(0, idx)
      if tr then
        reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "__AI_SHOULD_ROLLBACK__", true)
      end
      error("Simulated failure after partial mutation")
    end,
  },

  get_state_snapshot = {
    mutating = false,
    fn = snapshot_handler.get_state_snapshot,
  },

  apply_param_patch = {
    mutating = true,
    fn = patch_handler.apply_param_patch,
  },

  apply_stage_midi = {
    mutating = true,
    fn = stage_midi_handler.apply_stage_midi,
  },

  get_track_midi = {
    mutating = false,
    fn = midi_read_handler.get_track_midi,
  },

  render_audio = {
    mutating = false,
    fn = render_handler.make_handler(RENDERS_DIR),
  },

  commit_staged_tracks = {
    mutating = true,
    fn = session_handler.commit_staged_tracks,
  },

  rollback_last_turn = {
    mutating = false,
    fn = session_handler.rollback_last_turn,
  },

  reload_handlers = {
    mutating = false,
    fn = function(_job)
      local mods = {
        "handlers.snapshot",
        "handlers.patch",
        "handlers.stage_midi",
        "handlers.midi_read",
        "handlers.render",
        "handlers.session",
      }
      for i = 1, #mods do
        package.loaded[mods[i]] = nil
      end
      snapshot_handler = require("handlers.snapshot")
      patch_handler = require("handlers.patch")
      stage_midi_handler = require("handlers.stage_midi")
      midi_read_handler = require("handlers.midi_read")
      render_handler = require("handlers.render")
      session_handler = require("handlers.session")
      HANDLERS.get_state_snapshot.fn = snapshot_handler.get_state_snapshot
      HANDLERS.apply_param_patch.fn = patch_handler.apply_param_patch
      HANDLERS.apply_stage_midi.fn = stage_midi_handler.apply_stage_midi
      HANDLERS.get_track_midi.fn = midi_read_handler.get_track_midi
      HANDLERS.render_audio.fn = render_handler.make_handler(RENDERS_DIR)
      HANDLERS.commit_staged_tracks.fn = session_handler.commit_staged_tracks
      HANDLERS.rollback_last_turn.fn = session_handler.rollback_last_turn
      return { reloaded = mods }
    end,
  },
}

-- ---------------------------------------------------------------------------
-- Job Execution & Atomic Undo Wrapper
-- ---------------------------------------------------------------------------

local function execute_job(job, filename)
  local stem = filename:gsub("%.json$", "")
  local job_id = sanitize_id(job.job_id, stem)
  local action = tostring(job.action or "")
  local now = os.time()

  -- TTL validation
  local created_at = tonumber(job.created_at)
  local ttl_sec = tonumber(job.ttl_sec) or DEFAULT_TTL_SEC
  if not created_at or (now - created_at) > ttl_sec then
    local age = created_at and (now - created_at) or nil
    local err_msg = created_at
      and string.format("Job expired (age=%.2fs > ttl=%.2fs)", age, ttl_sec)
      or "Job missing valid created_at timestamp"
    log_msg("WARN", job_id .. ": " .. err_msg)
    write_deadletter(job_id, "expired", {
      job = job,
      reason = err_msg,
      received_at = now,
    })
    write_outbox(job_id, {
      ok = false,
      job_id = job_id,
      action = action,
      error_code = "JOB_EXPIRED",
      error = err_msg,
      age_sec = age,
      ttl_sec = ttl_sec,
    })
    return
  end

  -- Handler lookup
  local spec = HANDLERS[action]
  if not spec then
    local err_msg = "Unknown action: " .. action
    log_msg("WARN", job_id .. ": " .. err_msg)
    write_outbox(job_id, {
      ok = false,
      job_id = job_id,
      action = action,
      error_code = "UNKNOWN_ACTION",
      error = err_msg,
    })
    return
  end

  -- Project-binding check (prevents applying Song A patches to Song B)
  if job.expected_project_path ~= nil then
    local active_path = get_active_project_path()
    local expected_norm = normalize_path(tostring(job.expected_project_path))
    local active_norm = normalize_path(active_path)
    if expected_norm ~= active_norm then
      local err_msg = string.format(
        "Active project mismatch: expected '%s', got '%s'",
        tostring(job.expected_project_path),
        active_path
      )
      log_msg("WARN", job_id .. ": PROJECT_MISMATCH - " .. err_msg)
      write_outbox(job_id, {
        ok = false,
        job_id = job_id,
        action = action,
        error_code = "PROJECT_MISMATCH",
        error = err_msg,
        expected_project_path = job.expected_project_path,
        active_project_path = active_path,
      })
      return
    end
  end

  -- Read-only handler: no undo block
  if not spec.mutating then
    local ok, result_or_err = xpcall(function()
      return spec.fn(job)
    end, debug.traceback)
    if ok then
      write_outbox(job_id, {
        ok = true,
        job_id = job_id,
        action = action,
        result = result_or_err,
      })
    else
      log_msg("ERROR", job_id .. " (" .. action .. ") failed:\n" .. tostring(result_or_err))
      write_outbox(job_id, {
        ok = false,
        job_id = job_id,
        action = action,
        error_code = "EXECUTION_ERROR",
        error = tostring(result_or_err),
        rolled_back = false,
      })
    end
    return
  end

  -- Mutating handler: atomic all-or-nothing Undo block
  local turn_id = tostring(job.turn_id or job_id)
  local desc = tostring(job.description or action)
  local undo_label = string.format("[AI:%s] %s", turn_id, desc)
  local before_changes = reaper.GetProjectStateChangeCount(0)

  reaper.PreventUIRefresh(1)
  reaper.Undo_BeginBlock2(0)
  local ok, result_or_err = xpcall(function()
    return spec.fn(job)
  end, debug.traceback)
  reaper.Undo_EndBlock2(0, undo_label, -1)
  reaper.PreventUIRefresh(-1)
  reaper.UpdateArrange()
  reaper.TrackList_AdjustWindows(false)

  local after_changes = reaper.GetProjectStateChangeCount(0)

  if ok then
    log_msg("INFO", string.format("OK %s (%s) undo='%s'", job_id, action, undo_label))
    write_outbox(job_id, {
      ok = true,
      job_id = job_id,
      action = action,
      result = result_or_err,
      undo_label = undo_label,
      project_changed = (after_changes ~= before_changes),
    })
  else
    local rolled_back = false
    if after_changes ~= before_changes and reaper.Undo_CanUndo2(0) == undo_label then
      reaper.Undo_DoUndo2(0)
      reaper.UpdateArrange()
      reaper.TrackList_AdjustWindows(false)
      rolled_back = true
    end
    log_msg(
      "ERROR",
      string.format(
        "FAIL %s (%s) rolled_back=%s undo='%s':\n%s",
        job_id,
        action,
        tostring(rolled_back),
        undo_label,
        tostring(result_or_err)
      )
    )
    write_outbox(job_id, {
      ok = false,
      job_id = job_id,
      action = action,
      error_code = "EXECUTION_ERROR",
      error = tostring(result_or_err),
      rolled_back = rolled_back,
      undo_label = undo_label,
    })
  end
end

-- ---------------------------------------------------------------------------
-- Inbox Polling (EnumerateFiles only — never io.popen)
-- ---------------------------------------------------------------------------

local function list_inbox_jobs()
  -- Clear REAPER's internal directory cache (-1) so deleted files aren't re-listed
  reaper.EnumerateFiles(INBOX_DIR, -1)
  local files = {}
  local idx = 0
  while true do
    local name = reaper.EnumerateFiles(INBOX_DIR, idx)
    if not name then
      break
    end
    if name:sub(-5) == ".json" then
      files[#files + 1] = name
    end
    idx = idx + 1
  end
  table.sort(files)
  return files
end

local function process_next_job()
  local files = list_inbox_jobs()
  if #files == 0 then
    return
  end

  local filename = files[1]
  local full_path = INBOX_DIR .. "/" .. filename
  local raw, read_err = read_file_bytes(full_path)
  if not raw then
    log_msg("WARN", "Failed to read inbox file " .. filename .. ": " .. tostring(read_err))
    return
  end

  -- Remove immediately after reading into memory (at-most-once execution)
  local rm_ok, rm_err = os.remove(full_path)
  if not rm_ok then
    log_msg("WARN", "Failed to remove inbox file " .. filename .. ": " .. tostring(rm_err))
  end

  local ok_dec, job = pcall(json.decode, raw)
  if not ok_dec or type(job) ~= "table" then
    local reason = ok_dec and "Decoded JSON root is not an object" or tostring(job)
    log_msg("WARN", "Malformed job JSON in " .. filename .. ": " .. reason)
    write_deadletter(filename, "invalid", {
      filename = filename,
      error = reason,
      raw = raw,
      received_at = os.time(),
    })
    return
  end

  execute_job(job, filename)
end

-- ---------------------------------------------------------------------------
-- Main Loop & Lifecycle
-- ---------------------------------------------------------------------------

local function on_exit()
  if STOPPED then
    return
  end
  STOPPED = true
  if section_id ~= nil and cmd_id ~= nil and cmd_id ~= 0 then
    reaper.SetToggleCommandState(section_id, cmd_id, 0)
    reaper.RefreshToolbar2(section_id, cmd_id)
  end
  write_heartbeat("stopped")
  log_msg("INFO", "Worker stopped cleanly.")
  reaper.ShowConsoleMsg("[REAPER-AI] Worker stopped.\n")
end

local function main_loop()
  local now = reaper.time_precise()
  if (now - LAST_HEARTBEAT_TIME) >= HEARTBEAT_INTERVAL_SEC then
    write_heartbeat("running")
    LAST_HEARTBEAT_TIME = now
  end

  local ok, err = xpcall(process_next_job, debug.traceback)
  if not ok then
    log_msg("ERROR", "Unhandled error in process_next_job:\n" .. tostring(err))
  end

  reaper.defer(main_loop)
end

-- Startup
ensure_dirs()
if section_id ~= nil and cmd_id ~= nil and cmd_id ~= 0 then
  reaper.SetToggleCommandState(section_id, cmd_id, 1)
  reaper.RefreshToolbar2(section_id, cmd_id)
end
reaper.atexit(on_exit)
write_heartbeat("running")
LAST_HEARTBEAT_TIME = reaper.time_precise()
log_msg("INFO", "Worker started. root=" .. root_dir .. " reaper=" .. reaper.GetAppVersion())
reaper.ShowConsoleMsg("[REAPER-AI] Worker started (watching ipc/inbox/).\n")

reaper.defer(main_loop)
