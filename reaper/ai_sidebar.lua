-- Native dockable REAPER Sidebar (ReaImGui) acting as a clean OpenCode Go wrapper.
-- Features:
--   * Honest status indicator (REAPER worker + OpenCode CLI)
--   * Dynamic OpenCode model dropdown (`--model` forwarding)
--   * Native OpenCode sessions (`--session` continuity + `Neu` reset)
--   * Live Thinking & Tool-Call stream while working + collapsible Details per answer
--   * 4 Quick Presets, multiline input, Red Cancel button, Green Commit & Red Rollback

local _, script_path, section_id, cmd_id = reaper.get_action_context()
script_path = (script_path or ""):gsub("\\", "/")

local reaper_dir = script_path:match("^(.*)/[^/]+$")
if not reaper_dir or reaper_dir == "" then
  reaper.MB("Konnte den Skript-Ordner nicht bestimmen.", "KI-Assistent", 0)
  return
end

local root_dir = reaper_dir:match("^(.*)/[^/]+$")
if not root_dir or root_dir == "" then
  reaper.MB("Konnte den Projekt-Ordner nicht bestimmen.", "KI-Assistent", 0)
  return
end

if not reaper.ImGui_GetBuiltinPath then
  reaper.MB(
    "ReaImGui ist noch nicht installiert.\n\n"
      .. "Führe einmalig 'scripts/setup_for_dad.ps1' aus (installiert ReaPack & ReaImGui automatisch) "
      .. "und starte REAPER danach neu.",
    "REAPER KI-Assistent",
    0
  )
  return
end

package.path = reaper.ImGui_GetBuiltinPath() .. "/?.lua;"
  .. reaper_dir .. "/lib/?.lua;"
  .. reaper_dir .. "/?.lua;"
  .. package.path

local ok_shim, shim_fn = pcall(require, "imgui")
local ImGui
if ok_shim and type(shim_fn) == "function" then
  ImGui = shim_fn("0.9")
else
  -- Direct fallback to native reaper.ImGui_* C++ API (works immediately with just reaper_imgui-x64.dll)
  ImGui = setmetatable({}, {
    __index = function(_, k)
      return reaper["ImGui_" .. k]
    end,
  })
end

local json = require("json")
local session_handler = require("handlers.session")

local IPC_DIR = root_dir .. "/ipc"
local HEARTBEAT_PATH = IPC_DIR .. "/heartbeat.json"
local MODELS_CACHE_PATH = IPC_DIR .. "/opencode_models.json"
local WORKER_LUA = reaper_dir .. "/agent_worker.lua"
local SIDEBAR_JOB_PY = root_dir .. "/app/sidebar_job.py"

local PYTHONW = root_dir .. "/bridge/.venv/Scripts/pythonw.exe"
if not reaper.file_exists(PYTHONW) then
  PYTHONW = root_dir .. "/bridge/.venv/Scripts/python.exe"
end

reaper.RecursiveCreateDirectory(IPC_DIR, 0)

-- ---------------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------------

local function read_file(path)
  local f = io.open(path, "rb")
  if not f then
    return nil
  end
  local data = f:read("*a")
  f:close()
  return data
end

local function write_json_atomic(target_path, payload)
  local tmp_path = target_path .. ".tmp"
  local ok_enc, encoded = pcall(json.encode, payload)
  if not ok_enc then
    return false
  end
  local f = io.open(tmp_path, "wb")
  if not f then
    return false
  end
  f:write(encoded)
  f:flush()
  f:close()
  os.remove(target_path)
  local ok_ren = os.rename(tmp_path, target_path)
  if not ok_ren then
    os.remove(tmp_path)
    return false
  end
  return true
end

local function is_worker_alive()
  local raw = read_file(HEARTBEAT_PATH)
  if not raw then
    return false
  end
  local ok, hb = pcall(json.decode, raw)
  if not ok or type(hb) ~= "table" then
    return false
  end
  if hb.status ~= "running" then
    return false
  end
  local ts = tonumber(hb.timestamp) or 0
  return (os.time() - ts) <= 6
end

local function ensure_worker_started()
  if is_worker_alive() then
    return true
  end
  if reaper.file_exists(WORKER_LUA) then
    local w_cmd = reaper.AddRemoveReaScript(true, 0, WORKER_LUA, true)
    if w_cmd and w_cmd ~= 0 then
      reaper.Main_OnCommand(w_cmd, 0)
      return true
    end
  end
  return false
end

local function collect_live_context()
  local track_count = reaper.CountTracks(0)
  local tracks = {}
  local staged_count = 0
  local sel_names = {}

  for i = 0, track_count - 1 do
    local tr = reaper.GetTrack(0, i)
    local _, name = reaper.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
    local is_staged = (name:sub(1, 8) == "[STAGE] ")
    if is_staged then
      staged_count = staged_count + 1
    end
    if reaper.IsTrackSelected(tr) then
      sel_names[#sel_names + 1] = (name ~= "" and name) or ("Spur " .. tostring(i + 1))
    end
    tracks[#tracks + 1] = {
      index = i,
      name = name,
      staged = is_staged,
    }
  end

  local ts_start, ts_end = reaper.GetSet_LoopTimeRange2(0, false, false, 0, 0, false)
  local _, proj_path = reaper.EnumProjects(-1)
  local proj_name = "Unbenanntes Projekt"
  if proj_path and proj_path ~= "" then
    local norm = proj_path:gsub("\\", "/")
    local base = norm:match("([^/]+)$") or norm
    proj_name = base:gsub("%.[rR][pP][pP]$", "")
  end

  return {
    connected = true,
    project_name = proj_name,
    track_count = track_count,
    staged_count = staged_count,
    selected_track_names = sel_names,
    time_selection = {
      active = (ts_end > ts_start),
      start_sec = ts_start,
      end_sec = ts_end,
    },
    tracks = tracks,
  }
end

-- ---------------------------------------------------------------------------
-- UI State & Model Cache
-- ---------------------------------------------------------------------------

local ctx = ImGui.CreateContext("REAPER KI-Assistent Sidebar")
local prompt_text = ""
local is_busy = false
local active_req_path = nil
local active_res_path = nil
local active_cancel_path = nil
local active_live_path = nil
local busy_started_at = 0
local last_live_poll = 0
local live_state = nil
local scroll_to_bottom = false
local job_counter = 0

local active_session_id = nil
local opencode_available = nil -- nil = checking, true/false once loaded
local available_models = { "(Standard)" }
local selected_model = "(Standard)"
local models_loading = false
local last_models_poll = 0

local messages = {
  {
    role = "ai",
    text = "Hallo! Sag mir einfach, was ich in REAPER für dich machen soll – oder klick auf eine der Schnelltasten.\n\nMit „Rückgängig“ unten ist jede Änderung mit einem Klick wieder weg.",
    trace = nil,
  },
}

local PRESETS = {
  {
    label = "Mix-Check (Was fehlt?)",
    prompt = "Analysiere das Projekt oder den markierten Bereich und erkläre mir kurz auf einfachem Deutsch, was gut klingt und was man verbessern könnte (erstmal nichts verändern).",
  },
  {
    label = "Spur aufräumen & polieren",
    prompt = "Räume die ausgewählte Spur (oder das Hauptinstrument) klanglich auf, verbessere Wärme/Klarheit und prüfe das Ergebnis mit analyze_audio.",
  },
  {
    label = "Audio -> MIDI erkennen",
    prompt = "Erkenne das ausgewählte Audio-Item als MIDI und lege es auf eine neue [STAGE]-Spur.",
  },
  {
    label = "Lautstärken balancieren",
    prompt = "Prüfe die Lautstärken aller Spuren, gleiche die Balance grob an und achte darauf, dass nichts übersteuert.",
  },
}

local function load_models_cache()
  local raw = read_file(MODELS_CACHE_PATH)
  if not raw or #raw == 0 then
    return false
  end
  local ok, data = pcall(json.decode, raw)
  if not ok or type(data) ~= "table" then
    return false
  end
  opencode_available = (data.available == true)
  local list = { "(Standard)" }
  if type(data.models) == "table" then
    for i = 1, #data.models do
      local m = tostring(data.models[i] or "")
      if m ~= "" then
        list[#list + 1] = m
      end
    end
  end
  available_models = list
  models_loading = false
  return true
end

local function refresh_models_async()
  if models_loading then
    return
  end
  models_loading = true
  os.remove(MODELS_CACHE_PATH)
  local cmd = string.format(
    '"%s" "%s" --list-models --out "%s"',
    PYTHONW, SIDEBAR_JOB_PY, MODELS_CACHE_PATH
  )
  reaper.ExecProcess(cmd, -1)
end

local function add_message(role, text, trace)
  messages[#messages + 1] = {
    role = role,
    text = tostring(text),
    trace = (type(trace) == "table" and #trace > 0) and trace or nil,
  }
  scroll_to_bottom = true
end

local function collect_recent_history()
  local hist = {}
  for i = 2, #messages do
    local m = messages[i]
    if m.role == "user" or m.role == "ai" then
      hist[#hist + 1] = { role = m.role, text = m.text }
    end
  end
  local max_keep = 8
  if #hist > max_keep then
    local trimmed = {}
    for i = #hist - max_keep + 1, #hist do
      trimmed[#trimmed + 1] = hist[i]
    end
    return trimmed
  end
  return hist
end

local function submit_prompt(text)
  local clean = tostring(text or ""):match("^%s*(.-)%s*$")
  if not clean or clean == "" or is_busy then
    return
  end

  ensure_worker_started()
  local history_before = collect_recent_history()
  add_message("user", clean)
  prompt_text = ""

  job_counter = job_counter + 1
  local job_key = string.format("%d_%d", os.time(), job_counter)
  local req_path = IPC_DIR .. "/sidebar_req_" .. job_key .. ".json"
  local res_path = IPC_DIR .. "/sidebar_res_" .. job_key .. ".json"
  local cancel_path = IPC_DIR .. "/sidebar_cancel_" .. job_key .. ".flag"
  local live_path = IPC_DIR .. "/sidebar_live_" .. job_key .. ".json"

  local ok_w = write_json_atomic(req_path, {
    prompt = clean,
    reaper_status = collect_live_context(),
    history = history_before,
    model = (selected_model ~= "(Standard)") and selected_model or nil,
    session_id = active_session_id,
  })
  if not ok_w then
    add_message("err", "Konnte Anfrage-Datei nicht schreiben.")
    return
  end

  local cmd = string.format(
    '"%s" "%s" --req "%s" --res "%s" --cancel "%s" --live "%s"',
    PYTHONW, SIDEBAR_JOB_PY, req_path, res_path, cancel_path, live_path
  )
  reaper.ExecProcess(cmd, -1)

  is_busy = true
  active_req_path = req_path
  active_res_path = res_path
  active_cancel_path = cancel_path
  active_live_path = live_path
  live_state = { current_step = "Starte OpenCode…", events = {}, partial_text = "" }
  busy_started_at = reaper.time_precise()
  last_live_poll = 0
  scroll_to_bottom = true
end

local function cancel_active_job()
  if not is_busy or not active_cancel_path then
    return
  end
  local f = io.open(active_cancel_path, "wb")
  if f then
    f:write("cancel")
    f:close()
  end
end

local function poll_pending_job()
  local now = reaper.time_precise()

  if models_loading and (now - last_models_poll) >= 0.3 then
    last_models_poll = now
    if reaper.file_exists(MODELS_CACHE_PATH) then
      load_models_cache()
    end
  end

  if not is_busy or not active_res_path then
    return
  end

  -- Poll live thinking/tool stream ~6x/sec
  if active_live_path and (now - last_live_poll) >= 0.16 then
    last_live_poll = now
    if reaper.file_exists(active_live_path) then
      local lraw = read_file(active_live_path)
      if lraw and #lraw > 0 then
        local ok_l, parsed_l = pcall(json.decode, lraw)
        if ok_l and type(parsed_l) == "table" then
          live_state = parsed_l
          scroll_to_bottom = true
        end
      end
    end
  end

  if reaper.file_exists(active_res_path) then
    local raw = read_file(active_res_path)
    if raw and #raw > 0 then
      os.remove(active_res_path)
      if active_req_path then
        os.remove(active_req_path)
      end
      if active_live_path then
        os.remove(active_live_path)
      end
      local ok_dec, res = pcall(json.decode, raw)
      if ok_dec and type(res) == "table" then
        if res.session_id and tostring(res.session_id) ~= "" then
          active_session_id = tostring(res.session_id)
        end
        add_message(res.ok and "ai" or "err", res.reply or "Fertig!", res.trace)
      else
        add_message("err", "Antwort konnte nicht gelesen werden.")
      end
      is_busy = false
      active_req_path = nil
      active_res_path = nil
      active_cancel_path = nil
      active_live_path = nil
      live_state = nil
      return
    end
  end

  if (now - busy_started_at) > 210.0 then
    cancel_active_job()
    if active_req_path then
      os.remove(active_req_path)
    end
    if active_live_path then
      os.remove(active_live_path)
    end
    is_busy = false
    active_req_path = nil
    active_res_path = nil
    active_cancel_path = nil
    active_live_path = nil
    live_state = nil
    add_message("err", "Zeitüberschreitung – wähle oben ggf. ein schnelleres Modell oder einen kürzeren Bereich.")
  end
end

local function do_commit()
  reaper.PreventUIRefresh(1)
  reaper.Undo_BeginBlock2(0)
  local res = session_handler.commit_staged_tracks({})
  reaper.Undo_EndBlock2(0, "KI-Entwurf übernehmen", -1)
  reaper.PreventUIRefresh(-1)
  reaper.UpdateArrange()
  reaper.TrackList_AdjustWindows(false)

  local cnt = tonumber(res.committed_count) or 0
  if cnt == 0 then
    add_message("sys", "Alle Änderungen sind bereits übernommen (keine offenen [STAGE]-Spuren).")
  else
    add_message("sys", string.format("%d Entwurfsspur(en) dauerhaft übernommen!", cnt))
  end
end

local function do_rollback()
  local res = session_handler.rollback_last_turn({})
  add_message("sys", res.message or "Rückgängig ausgeführt.")
end

-- ---------------------------------------------------------------------------
-- Render Loop
-- ---------------------------------------------------------------------------

local function push_theme()
  ImGui.PushStyleVar(ctx, ImGui.StyleVar_WindowRounding(), 6)
  ImGui.PushStyleVar(ctx, ImGui.StyleVar_FrameRounding(), 6)
  ImGui.PushStyleVar(ctx, ImGui.StyleVar_WindowPadding(), 12, 12)
  ImGui.PushStyleVar(ctx, ImGui.StyleVar_ItemSpacing(), 8, 8)
  ImGui.PushStyleColor(ctx, ImGui.Col_WindowBg(), 0x13161BFF)
  ImGui.PushStyleColor(ctx, ImGui.Col_ChildBg(), 0x1C212BFF)
  ImGui.PushStyleColor(ctx, ImGui.Col_FrameBg(), 0x1C212BFF)
  ImGui.PushStyleColor(ctx, ImGui.Col_Button(), 0x252C39FF)
  ImGui.PushStyleColor(ctx, ImGui.Col_ButtonHovered(), 0x334155FF)
  ImGui.PushStyleColor(ctx, ImGui.Col_ButtonActive(), 0x1D4ED8FF)
  ImGui.PushStyleColor(ctx, ImGui.Col_Text(), 0xF3F6FBFF)
end

local function pop_theme()
  ImGui.PopStyleColor(ctx, 7)
  ImGui.PopStyleVar(ctx, 4)
end

local function render_trace_events(events)
  if type(events) ~= "table" then
    return
  end
  for ti = 1, #events do
    local ev = events[ti]
    if type(ev) == "table" and ev.text and ev.text ~= "" then
      ImGui.PushTextWrapPos(ctx, 0)
      if ev.kind == "tool" then
        ImGui.TextColored(ctx, 0x38BDF8FF, "[Tool] " .. tostring(ev.text))
      else
        ImGui.TextColored(ctx, 0x9AA7BDFF, tostring(ev.text))
      end
      ImGui.PopTextWrapPos(ctx)
    end
  end
end

local function loop()
  poll_pending_job()
  local live = collect_live_context()
  local worker_ok = is_worker_alive()

  push_theme()
  if ImGui.SetNextWindowDockID then
    ImGui.SetNextWindowDockID(ctx, -1, ImGui.Cond_FirstUseEver())
  end
  ImGui.SetNextWindowSize(ctx, 380, 720, ImGui.Cond_FirstUseEver())

  local visible, open = ImGui.Begin(ctx, "KI-Assistent", true)
  if visible then
    -- 1. Honest Status Header (Worker + OpenCode) + New Session button
    if not worker_ok then
      ImGui.TextColored(ctx, 0xEF4444FF, "● Worker startet…")
    elseif opencode_available == false then
      ImGui.TextColored(ctx, 0xF59E0BFF, "● OpenCode fehlt")
    else
      ImGui.TextColored(ctx, 0x22C55EFF, "● Bereit")
    end
    ImGui.SameLine(ctx)
    ImGui.TextColored(ctx, 0x9AA7BDFF, string.format("| %s (%d)", live.project_name, live.track_count))
    ImGui.SameLine(ctx)
    if not is_busy and ImGui.SmallButton and ImGui.SmallButton(ctx, "Neu") then
      messages = { messages[1] }
      active_session_id = nil
      scroll_to_bottom = true
    end

    -- 2. Model Selector Dropdown (forwards --model to OpenCode Go)
    local avail_w = ImGui.GetContentRegionAvail(ctx)
    ImGui.BeginDisabled(ctx, is_busy)
    if ImGui.SetNextItemWidth then
      ImGui.SetNextItemWidth(ctx, math.max(120, avail_w - 38))
    end
    local preview = selected_model:gsub("^opencode%-go/", "")
    if ImGui.BeginCombo(ctx, "##model_combo", "Modell: " .. preview) then
      for mi = 1, #available_models do
        local m_id = available_models[mi]
        local is_sel = (m_id == selected_model)
        local display = m_id:gsub("^opencode%-go/", "")
        if ImGui.Selectable(ctx, display .. "##m" .. tostring(mi), is_sel) then
          selected_model = m_id
        end
      end
      ImGui.EndCombo(ctx)
    end
    ImGui.SameLine(ctx)
    if ImGui.Button(ctx, models_loading and "…" or "R", 30, 0) then
      refresh_models_async()
    end
    ImGui.EndDisabled(ctx)

    if #live.selected_track_names > 0 then
      ImGui.TextColored(ctx, 0x93C5FDFF, "Aktiv: " .. table.concat(live.selected_track_names, ", "))
    end
    if live.time_selection.active then
      ImGui.TextColored(
        ctx,
        0xFCD34DFF,
        string.format("Markiert: %.1f s – %.1f s", live.time_selection.start_sec, live.time_selection.end_sec)
      )
    end
    ImGui.Separator(ctx)

    -- 3. 4 Quick Preset Buttons (2x2 grid)
    local half_w = math.max(80, (avail_w - 8) * 0.5)
    ImGui.BeginDisabled(ctx, is_busy)
    for i = 1, #PRESETS do
      if i % 2 == 0 then
        ImGui.SameLine(ctx)
      end
      if ImGui.Button(ctx, PRESETS[i].label, half_w, 32) then
        submit_prompt(PRESETS[i].prompt)
      end
    end
    ImGui.EndDisabled(ctx)

    ImGui.Separator(ctx)

    -- 4. Scrollable Chat + Live Thinking/Tool Feed
    local _, avail_h = ImGui.GetContentRegionAvail(ctx)
    local chat_h = math.max(120, avail_h - 155)
    local child_border_flag = (ImGui.ChildFlags_Borders and ImGui.ChildFlags_Borders())
      or (ImGui.ChildFlags_Border and ImGui.ChildFlags_Border())
      or 1
    if ImGui.BeginChild(ctx, "chat_scroll", -1, chat_h, child_border_flag) then
      for i = 1, #messages do
        local m = messages[i]
        if m.role == "user" then
          ImGui.TextColored(ctx, 0x60A5FAFF, "Du:")
          ImGui.PushTextWrapPos(ctx, 0)
          ImGui.Text(ctx, m.text)
          ImGui.PopTextWrapPos(ctx)
        elseif m.role == "ai" then
          ImGui.TextColored(ctx, 0x4ADE80FF, "KI-Assistent:")
          ImGui.PushTextWrapPos(ctx, 0)
          ImGui.Text(ctx, m.text)
          ImGui.PopTextWrapPos(ctx)
          if m.trace and #m.trace > 0 and ImGui.TreeNode then
            if ImGui.TreeNode(ctx, string.format("Details (%d Schritte)##tr%d", #m.trace, i)) then
              render_trace_events(m.trace)
              ImGui.TreePop(ctx)
            end
          end
          if ImGui.SetClipboardText and ImGui.SmallButton and ImGui.SmallButton(ctx, "Kopieren##cp" .. tostring(i)) then
            ImGui.SetClipboardText(ctx, tostring(m.text or ""))
          end
        elseif m.role == "sys" then
          ImGui.PushTextWrapPos(ctx, 0)
          ImGui.TextColored(ctx, 0x93C5FDFF, m.text)
          ImGui.PopTextWrapPos(ctx)
        else
          ImGui.PushTextWrapPos(ctx, 0)
          ImGui.TextColored(ctx, 0xF87171FF, m.text)
          ImGui.PopTextWrapPos(ctx)
        end
        ImGui.Spacing(ctx)
      end

      if is_busy then
        local elapsed = math.floor(reaper.time_precise() - busy_started_at)
        local step_txt = (live_state and live_state.current_step) or "Arbeite in REAPER…"
        ImGui.TextColored(ctx, 0xFCD34DFF, string.format("%s (%ds)", step_txt, elapsed))
        if live_state and live_state.events and #live_state.events > 0 then
          render_trace_events(live_state.events)
        end
        if live_state and live_state.partial_text and live_state.partial_text ~= "" then
          ImGui.PushTextWrapPos(ctx, 0)
          ImGui.TextColored(ctx, 0xE2E8F0FF, tostring(live_state.partial_text))
          ImGui.PopTextWrapPos(ctx)
        end
      end

      if scroll_to_bottom then
        ImGui.SetScrollHereY(ctx, 1.0)
        scroll_to_bottom = false
      end
      ImGui.EndChild(ctx)
    end

    -- 5. Multiline Prompt Input + Send / Cancel Button
    ImGui.BeginDisabled(ctx, is_busy)
    local changed, new_text = ImGui.InputTextMultiline(
      ctx,
      "##prompt_input",
      prompt_text,
      -1,
      58
    )
    if changed then
      prompt_text = new_text
    end

    if is_busy then
      ImGui.EndDisabled(ctx)
      ImGui.PushStyleColor(ctx, ImGui.Col_Button(), 0xB91C1CFF)
      ImGui.PushStyleColor(ctx, ImGui.Col_ButtonHovered(), 0xDC2626FF)
      if ImGui.Button(ctx, "■ Abbrechen", -1, 34) then
        cancel_active_job()
        add_message("sys", "Breche laufende Anfrage ab…")
      end
      ImGui.PopStyleColor(ctx, 2)
      ImGui.BeginDisabled(ctx, true)
    else
      ImGui.PushStyleColor(ctx, ImGui.Col_Button(), 0x2563EBFF)
      ImGui.PushStyleColor(ctx, ImGui.Col_ButtonHovered(), 0x1D4ED8FF)
      if ImGui.Button(ctx, "Ausführen", -1, 34) then
        submit_prompt(prompt_text)
      end
      ImGui.PopStyleColor(ctx, 2)
    end

    -- 6. Big Safety Buttons: Übernehmen (Green) & Rückgängig (Red)
    local has_stage = (live.staged_count > 0)
    local commit_label = has_stage
      and string.format("Übernehmen (%d)", live.staged_count)
      or "Übernehmen"

    ImGui.BeginDisabled(ctx, not has_stage)
    ImGui.PushStyleColor(ctx, ImGui.Col_Button(), 0x15803DFF)
    ImGui.PushStyleColor(ctx, ImGui.Col_ButtonHovered(), 0x16A34AFF)
    if ImGui.Button(ctx, commit_label, half_w, 38) then
      do_commit()
    end
    ImGui.PopStyleColor(ctx, 2)
    ImGui.EndDisabled(ctx)

    ImGui.SameLine(ctx)

    ImGui.PushStyleColor(ctx, ImGui.Col_Button(), 0xB91C1CFF)
    ImGui.PushStyleColor(ctx, ImGui.Col_ButtonHovered(), 0xDC2626FF)
    if ImGui.Button(ctx, "Rückgängig", half_w, 38) then
      do_rollback()
    end
    ImGui.PopStyleColor(ctx, 2)
    ImGui.EndDisabled(ctx)

    ImGui.End(ctx)
  end

  pop_theme()

  if open then
    reaper.defer(loop)
  end
end

-- Startup
ensure_worker_started()
if not load_models_cache() then
  refresh_models_async()
end
if section_id ~= nil and cmd_id ~= nil and cmd_id ~= 0 then
  reaper.SetToggleCommandState(section_id, cmd_id, 1)
  reaper.RefreshToolbar2(section_id, cmd_id)
end
reaper.atexit(function()
  cancel_active_job()
  if section_id ~= nil and cmd_id ~= nil and cmd_id ~= 0 then
    reaper.SetToggleCommandState(section_id, cmd_id, 0)
    reaper.RefreshToolbar2(section_id, cmd_id)
  end
end)

reaper.defer(loop)
