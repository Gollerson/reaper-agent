-- Pure-Lua RFC 8259 JSON encoder/decoder (Lua 5.3/5.4 compatible, no external deps).
-- Bundled for REAPER ReaScript IPC (preserves UTF-8 verbatim, safe NaN/Inf handling).

local M = {}

M.null = setmetatable({}, {
  __tostring = function()
    return "null"
  end,
})

local ARRAY_MT = { __jsontype = "array" }

function M.empty_array()
  return setmetatable({}, ARRAY_MT)
end

-- ---------------------------------------------------------------------------
-- Encoding
-- ---------------------------------------------------------------------------

local ESCAPE_MAP = {
  ["\\"] = "\\\\",
  ['"'] = '\\"',
  ["\b"] = "\\b",
  ["\f"] = "\\f",
  ["\n"] = "\\n",
  ["\r"] = "\\r",
  ["\t"] = "\\t",
}

local function escape_char(c)
  local mapped = ESCAPE_MAP[c]
  if mapped then
    return mapped
  end
  return string.format("\\u%04x", string.byte(c))
end

local function encode_string(s)
  -- Only escape backslash, quote, and ASCII control bytes 0x00..0x1F.
  -- Multi-byte UTF-8 sequences (>= 0x80) are preserved verbatim.
  return '"' .. s:gsub('[\\"\000-\031]', escape_char) .. '"'
end

local function encode_number(n)
  -- NaN or +/-Infinity are not valid JSON numbers; emit null safely.
  if n ~= n or n == math.huge or n == -math.huge then
    return "null"
  end
  if math.type and math.type(n) == "integer" then
    return string.format("%d", n)
  end
  if n % 1 == 0 and n >= -9007199254740992 and n <= 9007199254740992 then
    return string.format("%.0f", n)
  end
  return string.format("%.17g", n)
end

local function inspect_table(tbl)
  local mt = getmetatable(tbl)
  local forced_array = (mt ~= nil and mt.__jsontype == "array")
  local count = 0
  local max_idx = 0
  local all_pos_int = true

  for k, _ in pairs(tbl) do
    count = count + 1
    if type(k) == "number" and k >= 1 and k == math.floor(k) then
      if k > max_idx then
        max_idx = k
      end
    else
      all_pos_int = false
    end
  end

  if forced_array then
    if not all_pos_int then
      error("json.encode: table marked as array contains non-integer keys", 0)
    end
    return true, max_idx
  end

  if count > 0 and all_pos_int and count == max_idx then
    return true, max_idx
  end

  return false, count
end

local encode_value

encode_value = function(val, seen)
  if val == nil or val == M.null then
    return "null"
  end

  local t = type(val)
  if t == "boolean" then
    return val and "true" or "false"
  elseif t == "number" then
    return encode_number(val)
  elseif t == "string" then
    return encode_string(val)
  elseif t == "table" then
    if seen[val] then
      error("json.encode: circular table reference", 0)
    end
    seen[val] = true

    local is_arr, len = inspect_table(val)
    local out = {}
    if is_arr then
      for i = 1, len do
        out[i] = encode_value(val[i], seen)
      end
      seen[val] = nil
      return "[" .. table.concat(out, ",") .. "]"
    else
      local entries = {}
      for k, v in pairs(val) do
        local kt = type(k)
        if kt ~= "string" and kt ~= "number" then
          seen[val] = nil
          error("json.encode: unsupported object key type: " .. kt, 0)
        end
        entries[#entries + 1] = { key = tostring(k), val = v }
      end
      table.sort(entries, function(a, b)
        return a.key < b.key
      end)
      for i = 1, #entries do
        local entry = entries[i]
        out[i] = encode_string(entry.key) .. ":" .. encode_value(entry.val, seen)
      end
      seen[val] = nil
      return "{" .. table.concat(out, ",") .. "}"
    end
  else
    error("json.encode: unsupported value type: " .. t, 0)
  end
end

function M.encode(val)
  return encode_value(val, {})
end

-- ---------------------------------------------------------------------------
-- Decoding
-- ---------------------------------------------------------------------------

local function codepoint_to_utf8(cp)
  if cp <= 0x7F then
    return string.char(cp)
  elseif cp <= 0x7FF then
    local b1 = 0xC0 + math.floor(cp / 0x40)
    local b2 = 0x80 + (cp % 0x40)
    return string.char(b1, b2)
  elseif cp <= 0xFFFF then
    local b1 = 0xE0 + math.floor(cp / 0x1000)
    local b2 = 0x80 + (math.floor(cp / 0x40) % 0x40)
    local b3 = 0x80 + (cp % 0x40)
    return string.char(b1, b2, b3)
  elseif cp <= 0x10FFFF then
    local b1 = 0xF0 + math.floor(cp / 0x40000)
    local b2 = 0x80 + (math.floor(cp / 0x1000) % 0x40)
    local b3 = 0x80 + (math.floor(cp / 0x40) % 0x40)
    local b4 = 0x80 + (cp % 0x40)
    return string.char(b1, b2, b3, b4)
  end
  error("json.decode: invalid Unicode code point: " .. tostring(cp), 0)
end

local UNESCAPE_MAP = {
  ['"'] = '"',
  ["\\"] = "\\",
  ["/"] = "/",
  ["b"] = "\b",
  ["f"] = "\f",
  ["n"] = "\n",
  ["r"] = "\r",
  ["t"] = "\t",
}

local function decode_error(str, pos, msg)
  error(string.format("json.decode error at position %d: %s", pos, msg), 0)
end

local function skip_ws(str, pos)
  local _, next_pos = str:find("^[ \t\r\n]*", pos)
  return (next_pos or (pos - 1)) + 1
end

local function parse_hex4(str, pos)
  local hex = str:sub(pos, pos + 3)
  if #hex < 4 or not hex:match("^[0-9a-fA-F]+$") then
    decode_error(str, pos, "invalid \\uXXXX escape")
  end
  return tonumber(hex, 16)
end

local function parse_string(str, pos)
  local len = #str
  local i = pos + 1 -- skip opening quote
  local chunks = {}
  local chunk_start = i

  while i <= len do
    local b = str:byte(i)
    if b == 34 then -- '"'
      if i > chunk_start then
        chunks[#chunks + 1] = str:sub(chunk_start, i - 1)
      end
      return table.concat(chunks), i + 1
    elseif b == 92 then -- '\'
      if i > chunk_start then
        chunks[#chunks + 1] = str:sub(chunk_start, i - 1)
      end
      i = i + 1
      if i > len then
        decode_error(str, i, "unterminated escape sequence")
      end
      local esc = str:sub(i, i)
      local mapped = UNESCAPE_MAP[esc]
      if mapped then
        chunks[#chunks + 1] = mapped
        i = i + 1
      elseif esc == "u" then
        local cp = parse_hex4(str, i + 1)
        i = i + 5
        if cp >= 0xD800 and cp <= 0xDBFF then
          if str:sub(i, i + 1) ~= "\\u" then
            decode_error(str, i, "expected low surrogate after high surrogate")
          end
          local low = parse_hex4(str, i + 2)
          if low < 0xDC00 or low > 0xDFFF then
            decode_error(str, i, "invalid low surrogate code unit")
          end
          i = i + 6
          cp = 0x10000 + (cp - 0xD800) * 0x400 + (low - 0xDC00)
        elseif cp >= 0xDC00 and cp <= 0xDFFF then
          decode_error(str, i - 4, "unexpected low surrogate code unit")
        end
        chunks[#chunks + 1] = codepoint_to_utf8(cp)
      else
        decode_error(str, i, "invalid escape character: \\" .. esc)
      end
      chunk_start = i
    elseif b < 0x20 then
      decode_error(str, i, "unescaped control character in string")
    else
      i = i + 1
    end
  end

  decode_error(str, pos, "unterminated string")
end

local function parse_number(str, pos)
  local s, e = str:find("^-?0", pos)
  if not s then
    s, e = str:find("^-?[1-9][0-9]*", pos)
  end
  if not s then
    decode_error(str, pos, "invalid number")
  end

  local next_pos = e + 1
  if str:byte(next_pos) == 46 then -- '.'
    local fs, fe = str:find("^[0-9]+", next_pos + 1)
    if not fs then
      decode_error(str, next_pos, "expected digits after decimal point")
    end
    next_pos = fe + 1
  end

  local exp_ch = str:sub(next_pos, next_pos)
  if exp_ch == "e" or exp_ch == "E" then
    local es, ee = str:find("^[+-]?[0-9]+", next_pos + 1)
    if not es then
      decode_error(str, next_pos, "expected digits in exponent")
    end
    next_pos = ee + 1
  end

  local num_str = str:sub(pos, next_pos - 1)
  local num = tonumber(num_str)
  if num == nil then
    decode_error(str, pos, "failed to parse number: " .. num_str)
  end
  return num, next_pos
end

local parse_value

local function parse_array(str, pos)
  local arr = {}
  local idx = 0
  local i = skip_ws(str, pos + 1)

  if str:byte(i) == 93 then -- ']'
    return arr, i + 1
  end

  while true do
    local val
    val, i = parse_value(str, i)
    idx = idx + 1
    arr[idx] = val -- null decodes to nil cleanly
    i = skip_ws(str, i)
    local b = str:byte(i)
    if b == 93 then -- ']'
      return arr, i + 1
    elseif b == 44 then -- ','
      i = skip_ws(str, i + 1)
    else
      decode_error(str, i, "expected ',' or ']' in array")
    end
  end
end

local function parse_object(str, pos)
  local obj = {}
  local i = skip_ws(str, pos + 1)

  if str:byte(i) == 125 then -- '}'
    return obj, i + 1
  end

  while true do
    if str:byte(i) ~= 34 then -- '"'
      decode_error(str, i, "expected string key in object")
    end
    local key
    key, i = parse_string(str, i)
    i = skip_ws(str, i)
    if str:byte(i) ~= 58 then -- ':'
      decode_error(str, i, "expected ':' after object key")
    end
    i = skip_ws(str, i + 1)
    local val
    val, i = parse_value(str, i)
    obj[key] = val -- null decodes to nil cleanly
    i = skip_ws(str, i)
    local b = str:byte(i)
    if b == 125 then -- '}'
      return obj, i + 1
    elseif b == 44 then -- ','
      i = skip_ws(str, i + 1)
    else
      decode_error(str, i, "expected ',' or '}' in object")
    end
  end
end

parse_value = function(str, pos)
  local i = skip_ws(str, pos)
  if i > #str then
    decode_error(str, i, "unexpected end of JSON input")
  end

  local b = str:byte(i)
  if b == 123 then -- '{'
    return parse_object(str, i)
  elseif b == 91 then -- '['
    return parse_array(str, i)
  elseif b == 34 then -- '"'
    return parse_string(str, i)
  elseif b == 116 then -- 't'
    if str:sub(i, i + 3) == "true" then
      return true, i + 4
    end
    decode_error(str, i, "invalid literal")
  elseif b == 102 then -- 'f'
    if str:sub(i, i + 4) == "false" then
      return false, i + 5
    end
    decode_error(str, i, "invalid literal")
  elseif b == 110 then -- 'n'
    if str:sub(i, i + 3) == "null" then
      return nil, i + 4
    end
    decode_error(str, i, "invalid literal")
  elseif b == 45 or (b >= 48 and b <= 57) then -- '-' or '0'..'9'
    return parse_number(str, i)
  else
    decode_error(str, i, "unexpected character: " .. str:sub(i, i))
  end
end

function M.decode(str)
  if type(str) ~= "string" then
    error("json.decode: expected string, got " .. type(str), 0)
  end
  local val, pos = parse_value(str, 1)
  pos = skip_ws(str, pos)
  if pos <= #str then
    decode_error(str, pos, "unexpected trailing content")
  end
  return val
end

return M
