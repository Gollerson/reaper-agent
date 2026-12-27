-- 1-click REAPER toolbar launcher for the Dad-friendly KI-Assistent Web UI.
-- Launches bridge/.venv/Scripts/pythonw.exe app/web_harness.py --open silently
-- (no black console window!) and opens http://127.0.0.1:8765 in the browser.

local _, script_path = reaper.get_action_context()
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

local pythonw = root_dir .. "/bridge/.venv/Scripts/pythonw.exe"
if not reaper.file_exists(pythonw) then
  pythonw = root_dir .. "/bridge/.venv/Scripts/python.exe"
end

local harness_script = root_dir .. "/app/web_harness.py"
if not reaper.file_exists(harness_script) then
  reaper.MB(
    "KI-Assistent nicht gefunden:\n" .. harness_script,
    "KI-Assistent",
    0
  )
  return
end

-- Run asynchronously (-1 timeout) so REAPER never blocks.
local cmd = string.format('"%s" "%s" --open', pythonw, harness_script)
reaper.ExecProcess(cmd, -1)
