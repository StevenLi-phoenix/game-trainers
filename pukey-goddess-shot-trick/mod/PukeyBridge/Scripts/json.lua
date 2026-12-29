-- 极简 JSON：编码支持 nil 占位（json.null）、数组标记；解码严格。
local M = { null = setmetatable({}, { __tostring = function() return "null" end }) }
local arr_mt = {}
function M.array(t) return setmetatable(t or {}, arr_mt) end

local esc = { ['"'] = '\\"', ['\\'] = '\\\\', ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t', ['\b'] = '\\b', ['\f'] = '\\f' }
local function str(s) return '"' .. s:gsub('[%c"\\]', function(c) return esc[c] or string.format("\\u%04x", c:byte()) end) .. '"' end

local function enc(v, out, depth)
    if depth > 40 then out[#out + 1] = '"<too deep>"' return end
    local t = type(v)
    if v == nil or v == M.null then out[#out + 1] = "null"
    elseif t == "boolean" then out[#out + 1] = tostring(v)
    elseif t == "number" then
        if v ~= v or v == math.huge or v == -math.huge then out[#out + 1] = "null"
        elseif math.type(v) == "integer" then out[#out + 1] = tostring(v)
        else out[#out + 1] = string.format("%.7g", v) end
    elseif t == "string" then out[#out + 1] = str(v)
    elseif t == "table" then
        if getmetatable(v) == arr_mt or #v > 0 then
            out[#out + 1] = "["
            for i = 1, #v do if i > 1 then out[#out + 1] = "," end enc(v[i], out, depth + 1) end
            out[#out + 1] = "]"
        else
            out[#out + 1] = "{"
            local keys, first = {}, true
            for k in pairs(v) do keys[#keys + 1] = k end
            table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
            for _, k in ipairs(keys) do
                if not first then out[#out + 1] = "," end
                first = false
                out[#out + 1] = str(tostring(k)) .. ":"
                enc(v[k], out, depth + 1)
            end
            out[#out + 1] = "}"
        end
    else out[#out + 1] = str("<" .. t .. ">") end
end
function M.encode(v) local out = {} enc(v, out, 0) return table.concat(out) end

function M.decode(s)
    local i = 1
    local value
    local function ws() i = s:find("[^ \t\r\n]", i) or #s + 1 end
    local function fail(m) error("json: " .. m .. " at " .. i, 0) end
    local function string_()
        i = i + 1
        local b = {}
        while true do
            local c = s:sub(i, i)
            if c == "" then fail("unterminated string")
            elseif c == '"' then i = i + 1 return table.concat(b)
            elseif c == "\\" then
                local e = s:sub(i + 1, i + 1)
                if e == "u" then
                    local cp = tonumber(s:sub(i + 2, i + 5), 16)
                    i = i + 6
                    if cp >= 0xD800 and cp < 0xDC00 and s:sub(i, i + 1) == "\\u" then
                        cp = 0x10000 + (cp - 0xD800) * 0x400 + (tonumber(s:sub(i + 2, i + 5), 16) - 0xDC00)
                        i = i + 6
                    end
                    b[#b + 1] = utf8.char(cp)
                else
                    b[#b + 1] = ({ n = "\n", r = "\r", t = "\t", b = "\b", f = "\f" })[e] or e
                    i = i + 2
                end
            else
                local j = s:find('["\\]', i) or #s + 1
                b[#b + 1] = s:sub(i, j - 1)
                i = j
            end
        end
    end
    function value()
        ws()
        local c = s:sub(i, i)
        if c == "{" then
            local t = {}
            i = i + 1 ws()
            if s:sub(i, i) == "}" then i = i + 1 return t end
            while true do
                ws()
                if s:sub(i, i) ~= '"' then fail("key expected") end
                local k = string_()
                ws()
                if s:sub(i, i) ~= ":" then fail("':' expected") end
                i = i + 1
                t[k] = value()
                ws()
                local d = s:sub(i, i)
                i = i + 1
                if d == "}" then return t elseif d ~= "," then fail("',' expected") end
            end
        elseif c == "[" then
            local t = M.array({})
            i = i + 1 ws()
            if s:sub(i, i) == "]" then i = i + 1 return t end
            while true do
                t[#t + 1] = value()
                ws()
                local d = s:sub(i, i)
                i = i + 1
                if d == "]" then return t elseif d ~= "," then fail("',' expected") end
            end
        elseif c == '"' then return string_()
        elseif s:sub(i, i + 3) == "true" then i = i + 4 return true
        elseif s:sub(i, i + 4) == "false" then i = i + 5 return false
        elseif s:sub(i, i + 3) == "null" then i = i + 4 return nil
        else
            local n = s:match("^-?%d+%.?%d*[eE]?[+-]?%d*", i)
            if not n then fail("unexpected '" .. c .. "'") end
            i = i + #n
            return math.tointeger(tonumber(n)) or tonumber(n)
        end
    end
    return value()
end
return M
