-- C preprocessor #if expressions, unknown names are undecided (nil). Same as libzhlgen/ppexpr.py.

local M = {}

local function tokenize(expr)
    local tokens, i = {}, 1
    while i <= #expr do
        local c = expr:sub(i, i)
        if c:match("%s") then
            i = i + 1
        elseif c:match("[%a_]") then
            local name = expr:match("^[%w_]+", i)
            tokens[#tokens+1] = {kind = "name", value = name}
            i = i + #name
        elseif c:match("%d") then
            local text = expr:match("^[%w]+", i)
            local digits = text:gsub("[uUlL]+$", "")
            local value
            if digits:match("^0[xX]%x+$") then
                value = tonumber(digits:sub(3), 16)
            elseif digits:match("^0[bB][01]+$") then
                value = tonumber(digits:sub(3), 2)
            elseif digits:match("^0[0-7]*$") then
                value = tonumber(digits, 8)
            elseif digits:match("^%d+$") then
                value = tonumber(digits, 10)
            end
            if not value then error("bad number '" .. text .. "'", 0) end
            tokens[#tokens+1] = {kind = "num", value = value}
            i = i + #text
        else
            local op = expr:match("^<<", i) or expr:match("^>>", i) or expr:match("^<=", i) or expr:match("^>=", i)
                or expr:match("^==", i) or expr:match("^!=", i) or expr:match("^&&", i) or expr:match("^||", i)
                or expr:match("^[%(%)!~%*/%%%+%-<>&|%^%?:]", i)
            if not op then error("unexpected '" .. c .. "'", 0) end
            tokens[#tokens+1] = {kind = "op", value = op}
            i = i + #op
        end
    end
    return tokens
end

local function truth(v)
    if v == nil then return nil end
    return v ~= 0
end

local function bool(b) return b and 1 or 0 end

-- Binary operators, lowest precedence first
local levels = {
    {["|"] = function(a, b) return a | b end},
    {["^"] = function(a, b) return a ~ b end},
    {["&"] = function(a, b) return a & b end},
    {["=="] = function(a, b) return bool(a == b) end, ["!="] = function(a, b) return bool(a ~= b) end},
    {["<"] = function(a, b) return bool(a < b) end, ["<="] = function(a, b) return bool(a <= b) end,
     [">"] = function(a, b) return bool(a > b) end, [">="] = function(a, b) return bool(a >= b) end},
    {["<<"] = function(a, b) return a << b end, [">>"] = function(a, b) return a >> b end},
    {["+"] = function(a, b) return a + b end, ["-"] = function(a, b) return a - b end},
    {["*"] = function(a, b) return a * b end,
     ["/"] = function(a, b)
        if b == 0 then error("division by zero", 0) end
        local q = a // b
        if q < 0 and q * b ~= a then q = q + 1 end
        return q
     end,
     ["%"] = function(a, b)
        if b == 0 then error("division by zero", 0) end
        return math.fmod(a, b)
     end},
}

-- env: values, defined, closed (unknown names are 0)
function M.eval(expr, env)
    env = env or {}
    local values, defined = env.values or {}, env.defined or {}
    local tokens, pos = tokenize(expr), 1

    local function peek() return tokens[pos] end
    local function take(value)
        local t = tokens[pos]
        if not t or (value and t.value ~= value) then
            error(value and ("expected '" .. value .. "'") or "unexpected end", 0)
        end
        pos = pos + 1
        return t
    end
    local function isOp(value)
        local t = tokens[pos]
        return t and t.kind == "op" and t.value == value
    end

    local conditional

    local function primary()
        local t = take()
        if t.kind == "num" then return t.value end
        if t.kind == "op" then
            if t.value == "(" then
                local v = conditional()
                take(")")
                return v
            elseif t.value == "!" then
                local v = primary()
                if v == nil then return nil end
                return bool(v == 0)
            elseif t.value == "~" then
                local v = primary()
                return v and ~v
            elseif t.value == "-" then
                local v = primary()
                return v and -v
            elseif t.value == "+" then
                return primary()
            end
            error("unexpected '" .. t.value .. "'", 0)
        end
        if t.value == "defined" then
            local paren = isOp("(")
            if paren then take("(") end
            local name = take()
            if name.kind ~= "name" then error("defined needs a name", 0) end
            if paren then take(")") end
            local d = defined[name.value]
            if d == nil and values[name.value] ~= nil then d = true end
            if d == nil and env.closed then d = false end
            if d == nil then return nil end
            return bool(d)
        end
        local v = values[t.value]
        if v == nil and env.closed then v = 0 end
        return v
    end

    local function binary(level)
        if level > #levels then return primary() end
        local ops = levels[level]
        local left = binary(level + 1)
        while true do
            local t = peek()
            local f = t and t.kind == "op" and ops[t.value]
            if not f then return left end
            pos = pos + 1
            local right = binary(level + 1)
            if left == nil or right == nil then left = nil else left = f(left, right) end
        end
    end

    local function logicalAnd()
        local left = binary(1)
        while isOp("&&") do
            pos = pos + 1
            local right = binary(1)
            local a, b = truth(left), truth(right)
            if a == false or b == false then left = 0
            elseif a == nil or b == nil then left = nil
            else left = 1 end
        end
        return left
    end

    local function logicalOr()
        local left = logicalAnd()
        while isOp("||") do
            pos = pos + 1
            local right = logicalAnd()
            local a, b = truth(left), truth(right)
            if a == true or b == true then left = 1
            elseif a == nil or b == nil then left = nil
            else left = 0 end
        end
        return left
    end

    conditional = function()
        local c = logicalOr()
        if not isOp("?") then return c end
        pos = pos + 1
        local a = conditional()
        take(":")
        local b = conditional()
        local tc = truth(c)
        if tc == nil then
            if a ~= nil and a == b then return a end
            return nil
        end
        return tc and a or b
    end

    local value = conditional()
    if pos <= #tokens then error("unexpected '" .. tokens[pos].value .. "'", 0) end
    return value
end

-- true, false, or nil when undecided
function M.test(expr, env)
    return truth(M.eval(expr, env))
end

-- Strips comments
function M.stripComments(expr)
    return (expr:gsub("/%*.-%*/", " "):gsub("//.*$", ""):gsub("^%s+", ""):gsub("%s+$", ""))
end

-- Directive as #if expression
function M.directiveCondition(directive, expr)
    if directive == "if" or directive == "elif" then
        return "(" .. expr .. ")"
    elseif directive == "ifdef" or directive == "elifdef" then
        return "defined(" .. expr .. ")"
    elseif directive == "ifndef" or directive == "elifndef" then
        return "!defined(" .. expr .. ")"
    end
end

return M
