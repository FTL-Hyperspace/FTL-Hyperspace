local inputPath, funcPath, outputCPP, outputH, mode, ftlVersions = ...
local cparser = require("cparser")
local ppexpr = require("ppexpr")
local lfs = require("lfs")

-- Currently supported "HOST" modes
-- i386-*linux* -- GCC/LLVM
-- i386-*mingw* -- Windows GCC (or LLVM)
-- i386-*windows* -- MSVC
-- x86_64-*linux* -- GCC/LLVM
-- x86_64-*darwin -- LLVM

local arch
local archPushSize = 4 -- Bytes of default register/stack push size for the CPU architecture
if string.find(mode, "i386") ~= nil then
    arch = "i386"
elseif string.find(mode, "x86_64") ~= nil then
    arch = "x86_64"
    archPushSize = 8
else
    error("Unsupported Architecture")
end

-- local compiler
local isPOSIX = false -- TODO: Still use this, but should probably clean this up into just a check for SystemVi386ABI & SystemVAMD64ABI as it's kinda a mess where it's used right now
local useStackAlignment = false -- Aligns the stack before CALL instruction (as required by System V ABI specification)
local thiscallFirstArgumentECX = false -- Microsoft specific __thiscall, first argument is passed by ECX all others are stack. This does not affect MSVC vs GCC's order of the this argument.
local structPointerAfterHiddenArguments = false -- This affects order of a memory-passed struct pointer after hidden arguments like `this`, MSVC puts it after other hidden arguments, GCC puts it always as the first argument.
local memPassedStructsPoppedByCallee = false -- Do functions who are not normally callee cleanup for some stupid reason decide to cleanup one argument when passing a struct via memory... System V i386 ABI does this for some historical bizzare reason.
local useIntelASMSyntax = false -- True for Intel ASM, False for AT&T style. MSVC requires Intel, GCC can use either, Clang requires AT&T.
local saveAllRegistersForSomeReason = true
local recordClobberedRegisters = false
local stackAlignmentSize = 0x10
local useNaked = true
local compiler_passSmallStructsInTwoRegisters = true -- Should small structs be passed in EDX:EAX (or RDX:RAX) or only returned by memory pointer
-- TODO: Maybe read stdNamespaceSizes and some of these other compiler/libstdc++ configuration settings from a separate config file? Or maybe from the IDA stripped header file under different names?
local stdNamespaceSizes = {
    [ "string" ] = 28,
    [ "vector" ] = 16,
    [ "set" ] = 16,
    [ "pair" ] = 8
}
if string.find(mode, "linux") ~= nil then
    -- compiler = "gcc"
    useStackAlignment = true
    isPOSIX = true
    useIntelASMSyntax = false -- LLVM/Clang only supports AT&T Syntax, GCC supports both, so use AT&T Syntax instead of Intel
    saveAllRegistersForSomeReason = false
    useNaked = true
    recordClobberedRegisters = true
    if arch == "i386" then
        memPassedStructsPoppedByCallee = true
        compiler_passSmallStructsInTwoRegisters = false -- Pass all structs by memory even if they fit in EDX:EAX
        -- Note this stdNamespaceSizes is setup for GCC 4.8.5's libstdc++, these sizes might be different in newer versions, string most certainly is different.
        stdNamespaceSizes = {
            [ "string" ] = 28,
            [ "vector" ] = 12,
            [ "set" ] = 24, -- Unknown if correct
            [ "pair" ] = 8,
            [ "map" ] = 24
        }
    elseif arch == "x86_64" then
        -- Note this stdNamespaceSizes is setup for GCC 4.8.5's libstdc++, these sizes might be different in newer versions, string most certainly is different.
        stdNamespaceSizes = {
            [ "string" ] = 28,
            [ "vector" ] = 24,
            [ "set" ] = 48, -- Unknown if correct
            [ "pair" ] = 8,
            [ "map" ] = 48
        }
    end
elseif string.find(mode, "darwin") ~= nil then
    -- compiler = "gcc"
    useStackAlignment = true
    isPOSIX = true
	useIntelASMSyntax = false -- LLVM/Clang only supports AT&T Syntax, GCC supports both, so use AT&T Syntax instead of Intel
    saveAllRegistersForSomeReason = false
    useNaked = true
    recordClobberedRegisters = true
	if arch == "i386" then
		error("32-bit Darwin is not supported")
	elseif arch == "x86_64" then
		-- Note this stdNamespaceSizes is setup for GCC 4.8.5's libstdc++, these sizes might be different in newer versions, string most certainly is different.
		stdNamespaceSizes = {
			[ "string" ] = 28,
			[ "vector" ] = 24,
			[ "set" ] = 48, -- Unknown if correct
			[ "pair" ] = 8,
			[ "map" ] = 48
		}
    end
elseif string.find(mode, "windows") ~= nil then
    thiscallFirstArgumentECX = true
    structPointerAfterHiddenArguments = true
    useIntelASMSyntax = true -- Use Intel syntax with MSVC
    if arch == "i386" then
        stdNamespaceSizes = {
            [ "string" ] = 28,
            [ "vector" ] = 16,
            [ "set" ] = 16,
            [ "pair" ] = 8
        }
    elseif arch == "x86_64" then
        error("64-bit x86 is not yet supported for Windows MSVC")
    end
    -- compiler = "msvc"
elseif string.find(mode, "mingw") ~= nil then
    thiscallFirstArgumentECX = true
    if arch == "i386" then
        stdNamespaceSizes = {
            [ "string" ] = 24,
            [ "vector" ] = 12,
            [ "set" ] = 24, -- Unknown if correct
            [ "pair" ] = 8,
            [ "map" ] = 24
        }
    elseif arch == "x86_64" then
        error("64-bit x86 is not yet supported for Windows MinGW")
    end
    -- compiler = "gcc"
else
    error("Unsupported OS")
end

-- Correctly writes a signature as a C string, no more manual ???????/?
local function csig(sig)
    return ((sig or ""):gsub("\\%?", "?"):gsub("%?", "\\?"))
end

local function makeset(t)
    for k,v in ipairs(t) do
        t[v], t[k] = true, nil
    end
    return t
end

local hasFuncDef = {}
hasFuncDef.EntityFactory = true

local structs = {}
local namespaces = {}
local vtables = {}
local pools = {}
local functionsByFile = {}
local functions = {}
local overridenChild = {}

local globalVars = {}

local globalPreCode, globalPostCode

-- funcPath: one .zhl folder or "folder=versions;folder=versions", each folder behind #if FTL_VERSION_NUM
local funcSets = {}
for entry in funcPath:gmatch("[^;]+") do
    local path, versions = entry:match("^(.-)=([%d,]+)$")
    local set = {path = path or entry, versions = {}}
    for v in (versions or ftlVersions or ""):gmatch("%d+") do set.versions[#set.versions+1] = tonumber(v) end
    table.sort(set.versions)
    funcSets[#funcSets+1] = set
end
if #funcSets > 1 then
    table.sort(funcSets, function(a, b) return a.versions[1] < b.versions[1] end)
    local all = {}
    for i, set in ipairs(funcSets) do
        local conds = {}
        if i > 1 then conds[#conds+1] = "FTL_VERSION_NUM >= "..set.versions[1] end
        if i < #funcSets then conds[#conds+1] = "FTL_VERSION_NUM < "..funcSets[i+1].versions[1] end
        set.cond = table.concat(conds, " && ")
        for _, v in ipairs(set.versions) do all[#all+1] = v end
    end
    ftlVersions = table.concat(all, ",")
end
local curVersions = {}   -- versions of the folder being loaded
for v in (ftlVersions or ""):gmatch("%d+") do curVersions[#curVersions+1] = tonumber(v) end

-- Condition for the given folders, nil when in all
local function setsCond(sets)
    if #funcSets < 2 then return nil end
    local conds = {}
    for i, set in ipairs(funcSets) do
        if sets[i] then conds[#conds+1] = set.cond end
    end
    if #conds == #funcSets then return nil end
    return #conds == 1 and conds[1] or "("..table.concat(conds, ") || (")..")"
end

local function joinCond(a, b)
    if a and b then return "("..a..") && ("..b..")" end
    return a or b
end

-- struct {{ }} code per folder
local function mergeBySet(bySet)
    if not bySet then return nil end
    local first, same, n = nil, true, 0
    for i = 1, #funcSets do
        local c = bySet[i]
        if c then n = n + 1 end
        if i == 1 then first = c elseif c ~= first then same = false end
    end
    if same or #funcSets < 2 then return first end
    local out = {}
    for i, set in ipairs(funcSets) do
        if bySet[i] then out[#out+1] = "\n#if "..set.cond..bySet[i].."\n#endif" end
    end
    return table.concat(out)
end
local global = cparser.ParseDefinition("namespace Global {};")
global.dependencies = {}

local blacklist = makeset{
    "__m64";
    "__m128";
    "__m128d";
    "__m128i";
    "_EH4_SCOPETABLE_RECORD";
    "_EH4_SCOPETABLE";
    "struct_fileInfo";
    "struct_archive";
    "struct_a1";
    "struct_a1b";
    "struct_v3";
    "string_u";
    "LARGE_INTEGER";
    "type_info";
    "tagRECT";
}

function sortKeys(t)
    local sortedKeys = {}
    for k in pairs(t) do
        table.insert(sortedKeys, k)
    end
    table.sort(sortedKeys)
    return sortedKeys
end

----------------------------------------------------------------------------------
-- Read structure definitions generated by IDA

local f = io.open(inputPath, "r")
local str = f:read("*a")
f:close()

-- Preprocessor of the IDA header: conditions decided for all ftlVersions are resolved, others stay as __pp_* fields
local directiveLines = {}

-- nil when undecided
local function decide(directive, expr, versions)
    local cond = ppexpr.directiveCondition(directive, expr)
    if #versions == 0 then return ppexpr.test(cond) end
    local result
    for _, version in ipairs(versions) do
        local value = ppexpr.test(cond, {values = {FTL_VERSION_NUM = version}})
        if value == nil then return nil end
        if result ~= nil and value ~= result then return nil end
        result = value
    end
    return result
end

local function preprocess(text, versionList)
    local versions = {}
    for v in (versionList or ""):gmatch("%d+") do versions[#versions+1] = tonumber(v) end
    local out, stack = {}, {}
    local active = true
    local lineNo = 0
    local function passthrough(kind, line)
        directiveLines[#directiveLines+1] = line
        out[#out+1] = "__pp_" .. kind .. " l" .. #directiveLines .. ";"
    end
    local function fail(message)
        error(string.format("%s in %s line %d", message, inputPath, lineNo))
    end
    for line in (text .. "\n"):gmatch("(.-)\n") do
        lineNo = lineNo + 1
        local directive, expr = line:match("^%s*#%s*(%a+)%s*(.-)%s*$")
        if expr then expr = ppexpr.stripComments(expr) end
        local cond = directive and ppexpr.directiveCondition(directive, expr)
        local frame = stack[#stack]
        if directive == "if" or directive == "ifdef" or directive == "ifndef" then
            local ok, decided = pcall(decide, directive, expr, versions)
            if not ok then fail("#" .. directive .. " " .. expr .. ": " .. decided) end
            local new = {parent = active, extra = 0}
            if not active then
                new.mode = "dead"
            elseif decided ~= nil then
                new.mode, new.taken = "decided", decided
                active = decided
            else
                new.mode = "pass"
                passthrough("if", "#" .. directive .. " " .. expr)
            end
            stack[#stack+1] = new
        elseif cond or directive == "else" or directive == "endif" then
            if not frame then fail("#" .. directive .. " without #if") end
            if frame.mode == "dead" then
                if directive == "endif" then table.remove(stack) end
            elseif directive == "endif" then
                if frame.mode == "pass" then
                    for _ = 0, frame.extra do passthrough("endif", "#endif") end
                end
                active = frame.parent
                table.remove(stack)
            elseif directive == "else" then
                if frame.mode == "pass" then
                    passthrough("else", "#else")
                else
                    active = not frame.taken
                    frame.taken = true
                end
            elseif frame.mode == "pass" then
                -- #elif as #else #if
                passthrough("else", "#else")
                passthrough("if", "#if " .. cond)
                frame.extra = frame.extra + 1
            elseif frame.taken then
                active = false
            else
                local ok, decided = pcall(decide, "if", cond, versions)
                if not ok then fail("#" .. directive .. " " .. expr .. ": " .. decided) end
                if decided ~= nil then
                    active, frame.taken = decided, decided
                else
                    frame.mode = "pass"
                    active = true
                    passthrough("if", "#if " .. cond)
                end
            end
        elseif directive then
            fail("#" .. directive .. " is not supported")
        elseif active then
            out[#out+1] = line
        end
    end
    if #stack > 0 then fail("missing #endif") end
    return table.concat(out, "\n")
end

local function isDirective(f)
    return f.class:find("^__pp_") ~= nil
end
str = preprocess(str, ftlVersions)

local function directiveOf(f)
    local line = directiveLines[tonumber(f.name:sub(2))]
    local directive, expr = line:match("^#%s*(%a+)%s*(.-)%s*$")
    return directive, expr and (expr:gsub("%s*//.*$", ""))
end

cparser.UseIdaFormat(true)
local defs = cparser.ParseDefinitions(str)
cparser.UseIdaFormat(false)

local function shouldBlacklist(t)
    if t.template then return true end
    
    if not t.parent then
        return blacklist[t.class]
    else
        while t.parent do
            t = t.parent
            if t.template then return true end
        end
        if t.class == "std" then return true end
    end
    
    return false
end

local function getsize_alignment(t)
    -- May need further verification
    local size = 4
    local alignment = 4
    
    local field_size = 0
    local field_alignment = 0
    
    if not t.ptr or #t.ptr == 0 then
        local sdef = structs[t:cname()]
        if sdef and sdef.fields then
            size = 0
            alignment = 0
            if sdef.inherits then
                for _,f in ipairs(sdef.inherits) do
                    field_size, field_alignment = getsize_alignment(structs[f:cname()])
                    size = math.ceil(size/field_alignment)*field_alignment + field_size
                    alignment = math.max(alignment, field_alignment)
                end
            elseif sdef.vtable and (not sdef.vtableCond or decide("if", sdef.vtableCond, curVersions) ~= false) then
                size = math.ceil(size/4)*4 + 4 -- TODO: Is 4 correct on 64-bit?
                alignment = math.max(alignment, 4)
            end
            
            -- undecided #if counts its first branch
            local skip, stack = false, {}
            for _,f in ipairs(sdef.fields) do
                if isDirective(f) then
                    if f.class == "__pp_if" then
                        local directive, expr = directiveOf(f)
                        local value = decide(directive, expr, curVersions)
                        if value == nil then value = true end
                        stack[#stack+1] = {skip = skip, value = value}
                        skip = skip or not value
                    elseif f.class == "__pp_else" then
                        skip = stack[#stack].skip or stack[#stack].value
                    elseif f.class == "__pp_endif" then
                        skip = table.remove(stack).skip
                    end
                elseif not skip then
                    field_size, field_alignment = getsize_alignment(f)
                    size = math.ceil(size/field_alignment)*field_alignment + field_size
                    alignment = math.max(alignment, field_alignment)
                end
            end
        elseif t.class == "__int64" or t.class == "double" or t.class == 'uint64_t' or t.class == 'int64_t' then
            size = 8
            alignment = 8
        elseif t.class == "__int16" or t.class == "short" or t.class == 'uint16_t' or t.class == 'int16_t'  then
            size = 2
            alignment = 2
        elseif t.class == "__int8" or t.class == "char" or t.class == 'uint8_t' or t.class == 'int8_t' or t.class == "bool"  then
            size = 1
            alignment = 1
        elseif t.parent and t.parent.class == "std" then
            local stdStructSize = stdNamespaceSizes[t.class]
            if not stdStructSize then
                print("Warning, unknown size for std::" .. t.class)
            else
                size = stdNamespaceSizes[t.class]
            end
        elseif t.class == "SmartPointer" then
            size = 8
        elseif t.class == "ReferenceCount" then
            size = 12
        end 
    else
        size = archPushSize -- pointer size, only really ends up mattering on 64-bit as otherwise it was already 4
        alignment = archPushSize
    end
    
    if t.array and t.array > 1 then
        size = size + math.ceil(size/alignment)*alignment * (t.array-1)
    end
    
    return size, alignment
end

local function sizeof(t)
    local size
    local alignment
    
    size, alignment = getsize_alignment(t)
    
    return size
end

local function sizeof_aligned(t)
    return math.ceil(sizeof(t)/archPushSize)
end

----------------------------------------------------------------------------------
-- Perform some preprocessing on those structures

local function addDependency(v, name, ptr)
    local t = (ptr and 1) or 2
    
    v.dependencies[name] = math.max(v.dependencies[name] or 0, t)
    if v.parent then
        local ps = structs[v.parent:cname()]
        if ps then
            addDependency(ps, name, ptr)
        end
    end
end

local function processField(f, v)
    if not shouldBlacklist(f) then
        -- integer types
        if f.class == "_DWORD" then
            f.class, f.unsigned = "int", true
        elseif f.class == "_WORD" then
            f.class, f.unsigned = "short", true
        elseif f.class == "_BYTE" then
            f.class, f.unsigned = "char", true
        end
        
        -- struct dependencies
        local cname = f:cname()
        if structs[cname] then
            addDependency(v, cname, f:isPointer())
        end
    end
    
    -- template arguments
    for _,a in pairs(f.template or {}) do
        processField(a, v)
    end
    
    -- function arguments
    for _,a in pairs(f.args or {}) do
        processField(a, v)
    end
end

-- Register all non-blacklisted structs
for _,v in pairs(defs) do
    if not shouldBlacklist(v) then
        structs[v:cname()] = v
    end
end

-- Entity pools (we'll manually register those since they're a bit tricky)
--[[
for _,v in pairs(structs) do
    for k,f in pairs(v.fields) do
        local cname = f:cname()
        if structs[cname] and f.class:find("^Pool_") then
            local p = structs[cname]
            local pclass = p.fields[1].class
            local psize = p.fields[1].array
            
            pools[cname] = true
            f.class = "Pool"
            f.template = {
                setmetatable({class = pclass, ptr={}}, getmetatable(f)),
                setmetatable({class = tostring(psize), ptr={}}, getmetatable(f))
            }
        end
    end
end

for k,v in pairs(pools) do
    structs[k] = nil
end]]

-- vtables
for _,v in pairs(structs) do
    -- conditional vptr
    local f1, f2, f3 = v.fields[1], v.fields[2], v.fields[3]
    if f1 and f3 and f1.class == "__pp_if" and f2.name == "_vtable" and f3.class == "__pp_endif" then
        local directive, expr = directiveOf(f1)
        assert(directive == "if", "conditional _vtable needs #if in "..v:cname())
        v.vtableCond = expr
        table.remove(v.fields, 3)
        table.remove(v.fields, 1)
    end
    for k,f in pairs(v.fields) do
        local cname = f:cname()
        if k == 1 and f.name == "_vtable" and f:isPointer() and structs[cname] then
            -- vtables
            vtables[cname] = structs[cname]
            v.vtable = structs[cname]

            if v.vtable.fields[2] and v.vtable.fields[2].name == "Free" then
                -- hasFuncBeforeVirtDestructor = true
                v.hasVirtualDestructor = true
            elseif v.vtable.fields[1] and v.vtable.fields[1].name == "Free" then
                v.hasVirtualDestructor = true
            end
        end
    end
    
    if v.vtable then
        table.remove(v.fields, 1)
    end
end

for k,v in pairs(vtables) do
    -- HACK: consecutive functions with the same name but different arguments are compiled in reverse order by MSVC
    -- ... go figure
    local lastName
    local seqStart
    for i=1, #v.fields+1 do
        local f = v.fields[i]
        local name
        if f then
            name = f.name:gsub("__.*$", "")
        end
        
        if name == lastName then
            if not seqStart then
                seqStart = i-1
            end
        else
            if seqStart then
                local seqEnd = i-1
                for j=0, (seqEnd-seqStart-1)/2 do
                    v.fields[seqStart+j], v.fields[seqEnd-j] = v.fields[seqEnd-j], v.fields[seqStart+j]
                end
                seqStart = nil
            end
            lastName = name
        end
        
        if f and f.args and f.args[1] then f.args[1].hidden = true end
    end
    
    -- Process virtual functions with an implicit output argument
    for _,f in ipairs(v.fields) do
        if f.args and f.args[2] and f.args[2].name == "implicit_output" then
            table.remove(f.ptr)
            table.remove(f.args, 2)
        end
    end
    
    -- Remove this vtable from the structures list
    structs[k] = nil
end

-- remove any remaining vtables
for k,v in pairs(structs) do
    if v.class:lower():find("^vtable") then
        structs[k] = nil
    end
end

-- struct dependencies
for _,v in pairs(structs) do
    v.dependencies = {}
end

for _, v in pairs(structs) do
    -- nested classes
    if v.parent then
        local ps = structs[v.parent:cname()]
        if ps then
            if not ps.children then ps.children = {} end
            ps.children[v:cname()] = v
        else
            error(string.format("namespaces not supported yet (%s)", v.parent:cname()))
        end
    end

    -- track indices of fields to remove
    local removeIndices = {}

    for k,f in pairs(v.fields) do
        if not isDirective(f) then
            local cname = f:cname()
            if not f:isPointer() and structs[cname] and 
                (f.name == "_entity" or f.name == "_base" or f.name == "_collideable" or f.name == "_drone" or f.name == "_selectable" --[[ or f.name == "_shipObj" --]] or f.name == "_shipObject" or f.name == "_targetable") then 
                if v.inherits == nil then
                    v.inherits = {}
                end
                table.insert(v.inherits, f)
                addDependency(v, cname, false)
                hasFuncDef[cname] = true

                -- store the index for later removal
                table.insert(removeIndices, k)
            end
            processField(f, v)
        end
    end

    if v.vtable then
        for _, f in ipairs(v.vtable.fields) do
            processField(f, v)
        end
    end

    -- Sort indices in descending order before removing, so we don't mess up the positions
    table.sort(removeIndices, function(a, b) return a > b end)

    -- Remove fields at the specific indices
    for _, index in ipairs(removeIndices) do
        table.remove(v.fields, index)
    end

    -- Adjust the inheritanceFields order if needed: https://stackoverflow.com/questions/17328921/what-effect-does-the-order-of-inheritance-have-for-multiple-base-classes
    if #inheritanceFields >= 3 then
        -- Swap the second and third entries
        inheritanceFields[2], inheritanceFields[3] = inheritanceFields[3], inheritanceFields[2]
    end

    -- Add adjusted inheritanceFields to v.inherits
    for _, f in ipairs(inheritanceFields) do
        table.insert(v.inherits, f)
    end
end

----------------------------------------------------------------------------------
-- Load function definitions

local tfiles = {}
for setIndex, set in ipairs(funcSets) do
    for d in lfs.dir(set.path) do
        local name = d:match("^(.-)%.zhl$")
        local filepath = set.path.."/"..d
        local a = lfs.attributes(filepath)
        if name and a and a.mode == "file" then
            table.insert(tfiles, {
                path = filepath,
                name = name,
                set = setIndex
            })
        end
    end
end

table.sort(tfiles, function(a, b)
    if a.set ~= b.set then return a.set < b.set end
    return a.path < b.path
end)
local genericBySet, globalCodeBySet = {}, {Pre = {}, Const = {}, Post = {}}

local function sanitizeFunctionTemplates(str)
    -- cparser treats ``<identifier>`` after a function name as a register
    -- annotation and cannot parse comma-separated function template
    -- arguments.  These ZHL entries are concrete specializations, not C++
    -- templates that need to remain templated in the generated wrapper. Give
    -- every specialization a stable, legal and distinct wrapper name.
    -- Limit the rewrite to ZHL function declaration lines carrying a calling
    -- convention.  Generic ``struct {{...}}`` code can legitimately contain
    -- expressions such as ``std::vector<T>()`` and must remain untouched.
    local prefixed = "\n" .. str
    prefixed = prefixed:gsub(
        "(\n[^\r\n]*__[%w_]+[^\r\n]-)(::[%a_][%w_]*)"
        .. "(<([^>\r\n]+)>)(%s*%()",
        function(prefix, name, _, arguments, openParen)
            local suffix = arguments:gsub("[^%w_]", "_")
            suffix = suffix:gsub("_+", "_")
            suffix = suffix:gsub("^_", ""):gsub("_$", "")
            return prefix .. name .. "_template_" .. suffix .. openParen
        end)
    return prefixed:sub(2)
end

-- Splits a .zhl file by preprocessor conditions
local function splitConditions(str, filename)
    local pieces, stack, buf, depth, lineNo, startLine, inComment = {}, {}, {}, 0, 0, 1, false
    local function flush()
        local conds = {}
        for _, frame in ipairs(stack) do conds[#conds+1] = frame.cond end
        pieces[#pieces+1] = {text = table.concat(buf), cond = #conds > 0 and table.concat(conds, " && ") or nil, line = startLine}
        buf, startLine = {}, lineNo + 1
    end
    for line in str:gmatch("[^\n]*\n?") do
        if line == "" then break end
        lineNo = lineNo + 1
        local directive, expr
        if depth == 0 and not inComment then directive, expr = line:match("^%s*#%s*(%a+)%s*(.-)%s*$") end
        local frame = stack[#stack]
        local cond
        if directive then
            expr = ppexpr.stripComments(expr)
            cond = ppexpr.directiveCondition(directive, expr)
            if cond then
                local ok, message = pcall(ppexpr.eval, cond)
                if not ok then error(string.format("#%s %s: %s in %s line %d", directive, expr, message, filename, lineNo)) end
            elseif directive ~= "else" and directive ~= "endif" then
                error(string.format("#%s is not supported in %s line %d", directive, filename, lineNo))
            end
        end
        if directive == "ifdef" or directive == "ifndef" or directive == "if" then
            flush()
            stack[#stack+1] = {cond = cond, taken = {cond}}
        elseif cond or directive == "else" or directive == "endif" then
            if not frame then error(string.format("#%s without #if in %s line %d", directive, filename, lineNo)) end
            flush()
            if directive == "endif" then
                stack[#stack] = nil
            else
                local conds = {}
                for _, c in ipairs(frame.taken) do conds[#conds+1] = "!"..c end
                if cond then
                    frame.taken[#frame.taken+1] = cond
                    conds[#conds+1] = cond
                end
                frame.cond = "("..table.concat(conds, " && ")..")"
            end
        else
            buf[#buf+1] = line
            local i = 1
            while i <= #line do
                local two = line:sub(i, i + 1)
                if inComment then
                    if two == "*/" then inComment, i = false, i + 1 end
                elseif two == "//" then
                    break
                elseif two == "/*" then
                    inComment, i = true, i + 1
                elseif two == "{{" or two == "}}" then
                    depth, i = depth + (two == "{{" and 1 or -1), i + 1
                end
                i = i + 1
            end
        end
    end
    if #stack > 0 then error(string.format("missing #endif in %s", filename)) end
    flush()
    return pieces
end

for k,fd in ipairs(tfiles) do
    local name = fd.name
    curVersions = funcSets[fd.set].versions
    local filename = fd.path
    local str = ""
    local f = io.open(filename, "r")
    if f then
        str = f:read("*a")
        f:close()
    end

    str = sanitizeFunctionTemplates(str)
    
    local t = {}
    for _, piece in ipairs(splitConditions(str, filename)) do
        local pt, parsedTo = cparser.ParseFunctions(piece.text)
        if not pt then
            error(string.format("Failed to parse %s", filename))
        elseif not parsedTo or parsedTo <= #piece.text then
            local position = parsedTo or 1
            local prefix = piece.text:sub(1, math.max(0, position - 1))
            local line = piece.line + select(2, prefix:gsub("\n", ""))
            local excerpt = piece.text:sub(position, position + 120):gsub("[\r\n]+", " ")
            io.stderr:write(string.format(
                "WARNING: stopped parsing %s at line %d near: %s\n",
                filename, line, excerpt))
        end
        for _, func in ipairs(pt) do
            func.cond = piece.cond
            func.set = fd.set
            t[#t+1] = func
        end
    end
    
    -- Preprocess functions and their arguments
    local inVtable = false
    for _, func in ipairs(t) do
        -- vtable slots in order, [N]: jumps to slot N
        if func.declare and (func.sig or func.vtableIndex) then
            error(string.format("declare %s in %s has a signature: a declared function is implemented in Hyperspace", func.name, filename))
        end
        if func.override and not inVtable then
            error(string.format("override %s in %s is not after a vtable declaration", func.name, filename))
        end
        if func.vtableIndex then
            if not inVtable then
                error(string.format("[%s]: in %s is not after a vtable declaration", func.vtableIndex, filename))
            end
            func.sig = "#["..func.vtableIndex.."]"
        end
        if func.vtable then
            func.name, func.class, func.ptr = func.class, "void", {"*", "*"}
            -- The '#' symbol is only used internally. The Scanner needs it t know a function belongs to a vtable. (# can theoretically be written manually)
            if func.sig and func.sig:sub(1, 1) ~= "#" then
                local prefix = func.isOffsetVariable and "#*" or "#"
                func.sig = prefix..func.sig:gsub("|", "|"..prefix)
            end
            inVtable = true
        elseif (func.sig and func.sig ~= "#" and not func.sig:match("^#%[%d+%]$")) or func.struct then
            inVtable = false
        elseif inVtable and func.args and not func.redirect and not func.declare and not func.sig then
            func.sig = "#"
        end

        if func.struct then
            -- Generic code and extra dependencies for structs
            local s = structs[func:cname()]
            if s then
                if func.generic_code then
                    genericBySet[s] = genericBySet[s] or {}
                    genericBySet[s][fd.set] = (genericBySet[s][fd.set] or "")..func.generic_code
                end

                if func.depends then
                    for _,d in ipairs(func.depends) do
                        local dname = d:cname()
                        if (string.find(dname, func:cname().."::")) then overridenChild[dname] = true end
                        addDependency(s, dname, false)
                    end
                end
            else
                local n = func:cname()
                if n == "GlobalPre" then
                    globalCodeBySet.Pre[fd.set] = (globalCodeBySet.Pre[fd.set] or "")..func.generic_code:gsub("\n\t", "\n")
                elseif n == "GlobalConst" then
                    globalConstDependencies = globalConstDependencies or {}
                    local dummy = {dependencies = globalConstDependencies}
                    
                    if func.depends then
                        for _,d in ipairs(func.depends) do
                            local dname = d:cname()
                            addDependency(dummy, dname, false)
                        end
                    end
                    
                    globalCodeBySet.Const[fd.set] = (globalCodeBySet.Const[fd.set] or "")..func.generic_code:gsub("\n\t", "\n")
                elseif n == "GlobalPost" then
                    globalCodeBySet.Post[fd.set] = (globalCodeBySet.Post[fd.set] or "")..func.generic_code:gsub("\n\t", "\n")
                end
            end
        elseif func.redirect then
            if not func.redirectTarget then
                error(string.format("redirect %s in %s has no ->{target}", func.name, filename))
            end
            functions[#functions+1] = func
        elseif func.args then
            -- Detect member functions
            if func.args[1] and func.args[1].name == "this" then
                func.thiscall = true
                func.args[1].hidden = true
            end
            
            -- Check if this function returns a struct
            local isImplicitType = true
            if func.class == "double" or func.class == "__int64" or func.class == "uint64_t" or func.class == "int64_t" then
                isImplicitType = false
            elseif func.class == "pair" and not isPOSIX then
                isImplicitType = false
            end
                
            local structMaxRegisterPassSize
            if compiler_passSmallStructsInTwoRegisters then
                structMaxRegisterPassSize = archPushSize * 2
            else
                structMaxRegisterPassSize = archPushSize
            end

            if sizeof(func) > structMaxRegisterPassSize and isImplicitType then
                -- if it does, insert a pointer to that struct as the first argument (second if first one is "this" and using MSVC)
                local i = 1
                -- Maybe simplified to just?
                -- if func.thiscall and compiler == "msvc" then
                --     i = 2
                -- end
                if structPointerAfterHiddenArguments then
                    while func.args[i] and func.args[i].hidden do i = i + 1 end
                end
                
                local a = cparser.ParseDefinition(string.format("%s *implicit_output;", func:cname()))
                a.reg = func.reg
                a.hidden = true
                if memPassedStructsPoppedByCallee then
                    func.memPassedPointer = true
                end
                table.insert(func.args, i, a)
            elseif sizeof(func) == archPushSize * 2 then
                func.longlong = true
            end
            
            if func.callingConvention ~= nil then
                local i = 0
                for k, arg in ipairs(func.args) do
                    arg.size = sizeof_aligned(arg)

                    if arch == "i386" then
                        if arg.size > archPushSize then -- Make sure under max size of struct passing in registers in argument for architecture/ABI, i386 Microsoft & System V is just single register I think but not certain. Above this size, use stack.
                            arg.reg = nil
                        else
                            i = i + 1
                        end

                        if func.callingConvention == "__cdecl" then
                            arg.reg = nil
                        elseif func.callingConvention == "__thiscall" then -- TODO: Print warning if __thiscall used on Linux, it's valid but results in Microsoft style passing on ECX
                            if i == 1 then
                                -- TODO: Support that arg #2 is ECX when using MSVC if and only if there was a return struct larger than 8 bytes. On GCC, first arg in thiscall is always ECX regardless of if it is the actual *this
                                arg.reg = "ecx"
                            else
                                arg.reg = nil
                            end
                        elseif func.callingConvention == "__regparm1" then
                            if i == 1 then
                                arg.reg = "eax"
                            else
                                arg.reg = nil
                            end
                        elseif func.callingConvention == "__regparm2" then
                            if i == 1 then
                                arg.reg = "eax"
                            elseif i == 2 then
                                arg.reg = "edx"
                            else
                                arg.reg = nil
                            end
                        elseif func.callingConvention == "__regparm3" then
                            if i == 1 then
                                arg.reg = "eax"
                            elseif i == 2 then
                                arg.reg = "edx"
                            elseif i == 3 then
                                arg.reg = "ecx"
                            else
                                arg.reg = nil
                            end
                        elseif func.callingConvention == "__vectorcall" then
                            -- TODO: Need to be aware of if arg is int or SSE type?
                            error("Unimplemented calling convention for x86: " .. func.callingConvention)
                        elseif func.callingConvention == "__fastcall" then
                            if i == 1 then
                                arg.reg = "ecx"
                            elseif i == 2 then
                                arg.reg = "edx"
                            else
                                arg.reg = nil
                            end
                        else
                            error("Unsupported calling convention for x86: " .. func.callingConvention)
                        end
                    elseif arch == "x86_64" then
                        i = i + 1
                        if func.callingConvention == "__amd64" then
                            -- Don't set any registers for AMD64 or do any computation for stack stuff, although registers are used none of the assembly code we use for x86_64 ever needs to know it so we just skip all this nonsense.
                        elseif func.callingConvention == "__vectorcall" then
                        else
                            error("Unsupported calling convention for x86_64: " .. func.callingConvention)
                        end
                    end
                end
            elseif arch == "x86_64" then
                error("Calling convention required on x86_64")
            else
                -- Precompute stack positions for all arguments
                local stackPos = 8
                local pushSize = 0
                local flt_i = 1
                local int_i = 1
                for k, arg in ipairs(func.args) do
                    arg.size = sizeof_aligned(arg)
                    if k == 1 and func.thiscall and arg.reg == "ecx" and thiscallFirstArgumentECX then
                        assert(arg.size == 1)
                    else
                        arg.pos = stackPos
                        local argMemory = archPushSize * arg.size
                        stackPos = stackPos + argMemory
                        if not arg.reg then
                            pushSize = pushSize + argMemory
                        end
                    end
                end
                
                func.stacksize = stackPos - 8 -- size of the stack for cleanup (the stack size the hook was called with, includes register targeted args if they were passed to this hook on the stack)
                func.stackCallPushSize = pushSize -- Size of the stack in the CALL to the target function (original size in target, ignores register args)
            end
            
            -- Special behaviour for void functions
            if func.class == "void" and (not func.ptr or #func.ptr == 0) then
                func.void = true
            end
            
            -- Process dependencies and register the function
            local ps = global
            if func.varparent then
                ps = structs[func.varparent:cname()] or global
            end
            
            processField(func, ps)
            
            if not func.override then
                if not ps.funcs then ps.funcs = {} end
                ps.funcs[#ps.funcs+1] = func

                if not functionsByFile[name] then functionsByFile[name] = {} end
                local fbb = functionsByFile[name]
                fbb[#fbb+1] = func
            end
            functions[#functions+1] = func
        else
            -- Global variable, register it (todo: handle static members too)
            functions[#functions+1] = func
        end
    end
end

curVersions = {}
for v in (ftlVersions or ""):gmatch("%d+") do curVersions[#curVersions+1] = tonumber(v) end
for s, bySet in pairs(genericBySet) do
    s.generic_code = mergeBySet(bySet)
end
globalPreCode = mergeBySet(globalCodeBySet.Pre)
globalConstCode = mergeBySet(globalCodeBySet.Const)
globalPostCode = mergeBySet(globalCodeBySet.Post)

----------------------------------------------------------------------------------
-- Write those structs

local written = {}
local writing = {}
local prototypeWritten = {}
local included = {}

local function fileWriter(path)
    print(path)
    return setmetatable({
        f = io.open(path, "w");
        i = 0;
        included = {};
        declared = {};
    }, {
        __call = function(self, fmt, ...)
            local sp = string.rep("\t", self.i)
            local str = string.format(fmt, ...):gsub("\n", "\n"..sp)
            self.f:write(str)
        end,
        __index = {
            indent = function(self) self.i = self.i + 1 end;
            unindent = function(self) self.i = math.max(self.i - 1, 0) end;
            close = function(self) self.f:close() end;
        }
    })
end

---------------------------------------------------------------
-- Child structs

local writeStruct

local function writeChildStructs(struct, out)
    local cname = struct:cname()
    
--[==[
    -- Child structs
    if cname == "EntityFactory" then
        out([[

template <class T, int Size> struct Pool
{
    T _data[Size];
    int _current;
};
]])
    end
]==]
    local children = struct.children or {}
    local sortedChildrenKeys = sortKeys(children)
    for _,k in ipairs(sortedChildrenKeys) do
        if not overridenChild[children[k]:cname()] then
            writeStruct(children[k], out, struct)
        end
    end
end

---------------------------------------------------------------
-- Fields

local function writeFields(struct, out)
    for _,f in pairs(struct.fields) do
        if isDirective(f) then
            out("\n%s", directiveLines[tonumber(f.name:sub(2))])
        else
            out("\n%s;", f:toStringFull(struct))
        end
    end
end

---------------------------------------------------------------
-- Virtual functions

local ref_exceptions = {
    void = true;
    int = true;
    char = true;
    VertexAttributeDescriptor = true;
    ShaderInitData = true;
}

local function compareFuncs(f1, f2)
    if f1.name:gsub("__.*$", "") ~= f2.name:gsub("__.*$", "") then
        return false
    end
    
    if not f1.args and not f2.args then
        return true
    end
    
    local n1, n2 = 0, 0
    for _, a in ipairs(f1.args) do
        if not a.hidden then
            n1 = n1 + 1
        end
    end
    for _, a in ipairs(f2.args) do
        if not a.hidden then
            n2 = n2 + 1
        end
    end
    
    return n1 == n2
end

-- Signature as C string, '?' escaped against trigraphs
local function csig(sig)
    return ((sig or ""):gsub("\\%?", "?"):gsub("%?", "\\?"))
end

-- One vtable entry
local function virtualText(struct, f, name, declared)
    local t = {}
    local function out(fmt, ...) t[#t+1] = string.format(fmt, ...) end
    if f.name == "Free" then -- this is actually a virtual destructor
        if declared then
            out("\n%s virtual ~%s();", f.declare and "LIBZHL_DECLARED" or "LIBZHL_API", struct.class)
        else
            out("\nvirtual ~%s() {}", struct.class)
        end
    elseif f.args then
        if declared then
            out("\n%s virtual %s%s(", f.declare and "LIBZHL_DECLARED" or "LIBZHL_API", f:toString(), name)
        else
            out("\nvirtual %s%s(", f:toString(), name)
        end
        
        local i = 0
        for k,arg in ipairs(f.args) do
            if not arg.hidden then
                if i>0 then
                    out(", ")
                end
                
                -- replace pointers with references
                if arg.ptr and #arg.ptr == 1 and arg.ptr[1] == "*" then
                    local s = structs[arg:cname()]
                    if (not s or (not s.vtable and not s.inherits)) and not ref_exceptions[arg.class] then
                        arg.ptr[1] = "&"
                    end
                end
                
                local str = arg:toString()..(arg.name or "")
                if arg.default then
                    str = str.." = "..arg.default
                end
                
                out("%s", str)
                i = i+1
            end
        end
        
        if declared then
            out(");")
        else
            out(") LIBZHL_PLACEHOLDER")
        end
    else
        out("\nvirtual void v__%s();", name)
    end
    return table.concat(t)
end

local function writeVirtualFunctions(struct, out)
    if not struct.vtable then return end
    if struct.vtableCond then out("\n#if %s", struct.vtableCond) end
    
    for _,f in ipairs(struct.vtable.fields) do
        local name = f.name:gsub("__.*$", "")
        
        local bySet, nSets = {}, 0
        for _, func in ipairs(struct.funcs or {}) do
            local set = func.set or 1
            if not bySet[set] and compareFuncs(func, f) then
                bySet[set] = func
                nSets = nSets + 1
                func.virtualDeclared = true
            end
        end
        
        if nSets == 0 then
            out("%s", virtualText(struct, f, name, false))
        else
            local variants, order = {}, {}
            for set = 1, math.max(#funcSets, 1) do
                if bySet[set] then
                    local text = virtualText(struct, bySet[set], name, true)
                    if not variants[text] then variants[text] = {}; order[#order+1] = text end
                    variants[text][set] = true
                end
            end
            if #order == 1 and nSets == math.max(#funcSets, 1) then
                out("%s", order[1])
            else
                for i, text in ipairs(order) do
                    out("\n#%s %s%s", i == 1 and "if" or "elif", setsCond(variants[text]), text)
                end
                if nSets < #funcSets then
                    out("\n#else%s", virtualText(struct, f, name, false))
                end
                out("\n#endif")
            end
        end
    end
    if struct.vtableCond then out("\n#endif") end
end

---------------------------------------------------------------
-- Functions

local function argsToString(func, names, def, includeThis, hideType, suffix)
    local t = {}
    local i = 0
    for _, arg in ipairs(func.args) do
        if not arg.hidden or (includeThis and arg.name == "this") then
            local str = ""
            if not hideType then
                str = arg:toString()
            end
            if names then
                if arg.name == nil then
                    error(string.format(
                        "Missing argument name while generating %s (argument type: %s)",
                        func.name or "<unnamed function>", arg:toString()))
                end
                str = str..arg.name
                if suffix ~= nil then
                    str = str..suffix
                end
                if def and arg.default then
                    str = str.." = "..arg.default
                end
            end
            t[#t+1] = str
        end
    end
    return table.concat(t, ", ")
end

local function writeFunctions(struct, out)
    if struct.funcs then
        table.sort(struct.funcs, function(a, b) return a.name < b.name end)
        local groups, order = {}, {}
        for _, func in ipairs(struct.funcs) do
            if func.declare and func.virtual and not func.virtualDeclared then
                error(string.format("declare virtual %s::%s has no entry in the VTable_%s of the stripped header", struct.class, func.name, struct.class))
            end
            if func.args and not func.virtualDeclared and not func.noHook then
                local t = {func.declare and "LIBZHL_DECLARED " or "LIBZHL_API "}
                if func.static then
                    t[#t+1] = "static "
                end
                if func.virtual then
                    t[#t+1] = "virtual "
                end
                
                if func.virtual and func.name == "Free" then
                    t[#t+1] = string.format("~%s();", struct.class)
                else
                    t[#t+1] = func:toString()

                    if not func.thiscall then
                        t[#t+1] = "__stdcall "
                    end
                    
                    t[#t+1] = func.name.."("..argsToString(func, true, true)..")"
                    if func.constfunc then t[#t+1] = " const" end
                    t[#t+1] = ";"
                end
                local text = table.concat(t)
                local key = (func.cond or "").."\0"..text
                if not groups[key] then
                    groups[key] = {text = text, cond = func.cond, sets = {}}
                    order[#order+1] = groups[key]
                end
                groups[key].sets[func.set or 1] = true
            end
        end
        for _, g in ipairs(order) do
            local cond = joinCond(g.cond, setsCond(g.sets))
            out("\n")
            if cond then out("#if %s\n", cond) end
            out("%s", g.text)
            if cond then out("\n#endif") end
        end
        
        if #struct.funcs > 0 then
            out("\n")
        end
    end
end

---------------------------------------------------------------
-- Full struct

function writeStructDependencies(dep, out, parent)
    local sortedDepKeys = sortKeys(dep)
    local lastWasStructPrototype = false
    for _,c in ipairs(sortedDepKeys) do
        local n = dep[c]
        local st = structs[c]
        if parent then
            if st.parent and st.parent:cname() == parent:cname() then
                writeStruct(st, out, parent)
                lastWasStructPrototype = false
            end
        else
            while st.parent do
                st = structs[st.parent:cname()]
                n = 2
            end
            c = st:cname()
            
            if n == 1 then
                if not out.declared[c] then
                    if not lastWasStructPrototype then out("\n") end
                    out('struct %s;\n', c)
                    out.declared[c] = true;
                    lastWasStructPrototype = true
                end
            else
                writeStruct(st, out)
                lastWasStructPrototype = false
            end
        end
    end
end

function writeStruct(struct, out, parent)
    local isGlobal = struct.class == "Global"
    
    local cname = struct:cname()
    if written[cname] or writing[cname] then return end
    if struct.parent and not writing[struct.parent:cname()] then return end
    
    writing[cname] = true
    
    -----------------------------------------------------
    -- If this struct depends on other structs, write those first
    writeStructDependencies(struct.dependencies, out, parent)
    
    -----------------------------------------------------
    -- Write the struct
    
    if not isGlobal then
        local head = struct:cname(parent)
        if struct.inherits then
            for i,v in ipairs(struct.inherits) do
                head = head..(i == 1 and " : " or ", ")..v:cname(parent)
            end
        end
        if struct.vtableCond then
            out("\n#if %s\nstruct LIBZHL_INTERFACE %s\n#else\nstruct %s\n#endif", struct.vtableCond, head, head)
        elseif struct.vtable then
            out("\nstruct LIBZHL_INTERFACE %s", head)
        else
            out("\nstruct %s", head)
        end
        out("\n{")
        if struct.generic_code then
            out("%s", struct.generic_code)
        end
        out:indent()
        
        writeChildStructs(struct, out)
        writeVirtualFunctions(struct, out)
    end
    
    writeFunctions(struct, out)
    writeFields(struct, out)
    
    if not isGlobal then
        out:unindent()
        if struct.attribute then
            out("\n} __attribute__%s;\n", struct.attribute)
        else
            out("\n};\n")
        end
    end
    
    writing[cname] = false
    written[cname] = true
end

---------------------------------------------------------------
-- Functions

local generatedFileComment = [[// GENERATED CODE - DO NOT MODIFY BY HAND
// To regenerate, run: ./libzhlgen/parsefuncs.sh

]]

local function writeFunctionWrappers(funcs, out)
    local name_h = outputH:match("([^/\\]+)$")

    out(generatedFileComment)
    out([[#include "%s"
#include "zhl_internal.h"

#ifdef _WIN32
    #define FUNC_NAKED __declspec(naked)
#elif defined(__linux__) || defined(__APPLE__)
    #if __clang__
    #elif __GNUC__ < 8
        #error "GCC version too old, must be at least version 8"
    #endif
    #define FUNC_NAKED __attribute__((naked))
#endif

using namespace ZHL;

]], name_h)
    
    local regid = {
        eax = 0;
        ecx = 1;
        edx = 2;
        ebx = 3;
        esp = 4;
        ebp = 5;
        esi = 6;
        edi = 7;
    }

    -- C++ function implementations
    local counter = 0;
    local curSet
    for _, func in ipairs(funcs) do
        if #funcSets > 1 and func.set ~= curSet then
            if curSet then out("#endif // %s\n\n", funcSets[curSet].path:match("[^/]+/[^/]+$")) end
            curSet = func.set
            out("#if %s // %s\n\n", funcSets[curSet].cond, funcSets[curSet].path:match("[^/]+/[^/]+$"))
        end
        -- Offline every #if branch is registered with its condition
        local condDefsOpen = false
        if func.cond then
            out("#if defined(ZHL_OFFLINE_SCAN) || (%s)\n#ifdef ZHL_OFFLINE_SCAN\nstatic ZHL::OfflineCondition _cond%d(\"%s\");\n#endif\n\n",
                func.cond, counter, (func.cond:gsub("\\", "\\\\"):gsub("\"", "\\\"")))
            condDefsOpen = true
        end
        local function endCondDefs(reopen)
            if not condDefsOpen then return end
            condDefsOpen = false
            out("#ifdef ZHL_OFFLINE_SCAN\nstatic ZHL::OfflineCondition _condEnd%d(nullptr);\n#endif\n#endif\n\n", counter)
            if reopen then out("#if %s\n\n", func.cond) end
        end
        if func.redirect then
            local name = func.name
            if func.varparent then name = func.varparent:cname().."::"..name end
            local modes = {funcMode = "FUNC_MODE", sigMode = "SIG_MODE", relMode = "REL_MODE"}
            out([[namespace _redirect%d
{
    static RedirectDefinition redirectObj("%s", "%s", RedirectDefinition::%s, "%s");
}

]], counter, name, csig(func.sig), modes[func.redirect], func.redirect == "sigMode" and csig(func.redirectTarget) or func.redirectTarget)
        elseif func.args and func.override then
            local funcptr
            if func.static or not func.varparent then
                funcptr = string.format("%s(*)(%s)", func:toString(), argsToString(func, false))
            else
                funcptr = string.format("%s(%s::*)(%s)%s", func:toString(), func.varparent:cname(), argsToString(func, false), (func.constfunc and " const") or "")
            end
            local name = func.varparent and (func.varparent:cname().."::"..func.name) or func.name
            out([[namespace _override%d
{
    static OverrideDefinition overrideObj("%s", typeid(%s), "%s");
}

]], counter, name, funcptr, csig(func.sig))
        elseif func.args then
            -- function definition
            out("namespace _func%d\n{\n", counter)
            if func.declare then
                -- Address taken at link time, virtual ones through a bridge
                local classname = func.varparent and func.varparent:cname()
                out("#ifdef ZHL_OFFLINE_SCAN\n    static void *func = 0;\n#else\n")
                if (func.virtual or func.virtualDeclared) and func.name == "Free" then
                    error(string.format("declare virtual %s: a declared destructor is not supported", classname))
                elseif classname and not func.static then
                    out("    struct bridge : %s { ZHL_NO_TAIL_CALL %scall(%s)%s { return %s::%s(%s); } };\n",
                        classname, func:toString(), argsToString(func, true), (func.constfunc and " const") or "",
                        classname, func.name, argsToString(func, true, false, false, true))
                    out("    static void *func = ZHL::MemberAddress(static_cast<%s(%s::*)(%s)%s>(&%s::%s), &bridge::call);\n",
                        func:toString(), classname, argsToString(func, false), (func.constfunc and " const") or "", classname, func.name)
                else
                    out("    static void *func = (void*)&%s;\n", classname and (classname.."::"..func.name) or func.name)
                end
                out("#endif\n")
            else
                out("    static void *func = 0;\n")
            end

            local isSystemVAMD64StandardCall = arch == "x86_64" and isPOSIX and func.callingConvention == "__amd64"

            if not isSystemVAMD64StandardCall then
                if #func.args == 0 then
                    out("\tstatic const short *argdata = NULL;\n")
                else
                    out("\tstatic short argdata[] = {")
                    i = 0
                    for _, arg in ipairs(func.args) do
                        if i>0 then
                            out(", ")
                        end
                        local reg = regid[arg.reg or ""] or 0xff
                        local sz = arg.size
                        
                        out("0x%x", reg + sz * 0x100)
                        i = i + 1
                    end
                    out("};\n")
                end
            end

            local isGlobal = not func.varparent
            local classname
            if func.varparent then classname = func.varparent:cname() end
            
            local flags = 0
            if not isSystemVAMD64StandardCall then
                if func.thiscall and not isPOSIX then flags = flags + 1 end
                if func.cleanup then flags = flags + 2 end
                if func.void then flags = flags + 4 end
                if func.longlong then flags = flags + 8 end
                if func.memPassedPointer then flags = flags + 16 end
            end
            -- A noHook definition only pins an address; it declares no arguments
            -- and generates no callable method, so its type describes nothing.
            if func.noHook then flags = flags + 64 end
            if func.declare then flags = flags + 128 end

            local funcptr
            if func.static or isGlobal then
                funcptr = string.format("%s(*)(%s)", func:toString(), argsToString(func, false))
            else
                funcptr = string.format("%s(%s::*)(%s)%s", func:toString(), classname, argsToString(func, false), (func.constfunc and " const") or "")
            end

            if isSystemVAMD64StandardCall then
                if isGlobal then
                    out("\tstatic FunctionDefinition funcObj(\"%s\", typeid(%s), \"%s\", nullptr, 0, %d, &func);\n", func.name, funcptr, csig(func.sig), flags)
                else
                    out("\tstatic FunctionDefinition funcObj(\"%s::%s\", typeid(%s), \"%s\", nullptr, 0, %d, &func);\n", classname, func.name, funcptr, csig(func.sig), flags)
                end
            else
                if isGlobal then
                    out("\tstatic FunctionDefinition funcObj(\"%s\", typeid(%s), \"%s\", argdata, %d, %d, &func);\n", func.name, funcptr, csig(func.sig), #func.args, flags)
                else
                    out("\tstatic FunctionDefinition funcObj(\"%s::%s\", typeid(%s), \"%s\", argdata, %d, %d, &func);\n", classname, func.name, funcptr, csig(func.sig), #func.args, flags)
                end
            end
            out("}\n\n")
            endCondDefs(true)

            if func.declare then
                -- Offline stub
                out("#ifdef ZHL_OFFLINE_SCAN\n%s%s(%s)%s { __builtin_trap(); }\n#endif\n\n", func:toString(),
                    classname and (classname.."::"..func.name) or func.name, argsToString(func, true), (func.constfunc and " const") or "")
            end
            
            local isDestructor = func.virtual and func.name == "Free"
            
            --if not func.virtual then
            --if func.name ~= "Free" then
            if not func.noHook and not func.declare then
                if func.callingConvention ~= nil then
                    if isDestructor then
                        out("%s::~%s(", classname, func.varparent.class)
                    elseif isGlobal then
                        out("%s__stdcall %s(", func:toString(), func.name) -- TODO: Eliminate __stdcall except on MSVC
                    else
                        out("%s%s::%s(", func:toString(), classname, func.name)
                    end

                    if isDestructor then
                        out(")")
                    else
                        out(argsToString(func, true))
                        out(")")
                        if func.constfunc then out(" const") end
                    end
                    
                    out("\n{\n")

                    -- TODO: Support MSVC style rather than GCC style __attribute__ NOTE: MSVC sucks, it requires __fastcall and shit in the cast, so like typedef whatever (__fastcall *ptr)(def)
                    -- TODO: Maybe support ms_hook_prologue for Win32 API functions
                    -- TODO: Maybe support force_align_arg_pointer?
                    out("\ttypedef %s", func:toString())
                    if arch == "i386" then
                        if func.callingConvention == "__cdecl" then -- TODO: In the future make cdecl imply cleanup
                            -- TODO: On Linux, cdecl is the default across the board (same as thiscall), it could be left out of the generated code
                            out("__attribute__((cdecl)) ")
                        elseif func.callingConvention == "__thiscall" then -- TODO: Print warning if __thiscall used on Linux, it's valid but results in Microsoft style passing on ECX
                            out("__attribute__((thiscall)) ")
                        elseif func.callingConvention == "__regparm1" then
                            out("__attribute__((regparm(1))) ")
                        elseif func.callingConvention == "__regparm2" then
                            out("__attribute__((regparm(2))) ")
                        elseif func.callingConvention == "__regparm3" then
                            out("__attribute__((regparm(3))) ")
                        elseif func.callingConvention == "__vectorcall" then
                            out("__attribute__((vectorcall)) ")
                        elseif func.callingConvention == "__fastcall" then
                            out("__attribute__((fastcall)) ")
                        else
                            error("Unsupported calling convention for x86: " .. func.callingConvention)
                        end
                    elseif arch == "x86_64" then
                        if func.callingConvention == "__amd64" then
                        elseif func.callingConvention == "__vectorcall" then
                            out("__attribute__((vectorcall)) ")
                        else
                            error("Unsupported calling convention for x86_64: " .. func.callingConvention)
                        end
                    end

                    out("(*custom_arg_funcptr_t)(")
                    out(argsToString(func, true, false, true, false, "_arg")) -- TODO: Need to hide implicit attributes (but leave this attribute)
                    out(");\n")
                    
                    out("\tcustom_arg_funcptr_t execfunc = (custom_arg_funcptr_t) _func%d::func;\n", counter)

			        -- Debug to monitor individual calls
                --  out("\n\t// Debug to monitor individual calls\n")
				--	out("\tprintf(\"Trying to call %s::%s at address: %p\n\", className, methodName, (void*)execfunc);\n\n", classname, func.name)
                    
					out("\treturn execfunc(")
                    out(argsToString(func, true, false, true, true)) -- TODO: Need to hide implicit attributes (but leave this attribute)
                    out(");\n")
                    out("}\n\n")
                elseif arch == "x86_64" then
                    error("Calling convention style definition required on x86_64, old register/assembly style not supported")
                else
                -- if true then
                    -- function implementation
                    if useNaked then
                        if isDestructor then
                            out("FUNC_NAKED %s::~%s(", classname, func.varparent.class)
                        elseif isGlobal then
                            out("FUNC_NAKED %s__stdcall %s(", func:toString(), func.name)
                        else
                            out("FUNC_NAKED %s%s::%s(", func:toString(), classname, func.name)
                        end
                    else
                        if isDestructor then
                            out("%s::~%s(", classname, func.varparent.class)
                        elseif isGlobal then
                            out("%s__stdcall %s(", func:toString(), func.name) -- TODO: Eliminate __stdcall except on MSVC
                        else
                            out("%s%s::%s(", func:toString(), classname, func.name)
                        end
                    end
                    
                    if isDestructor then
                        out(")")
                    else
                        out(argsToString(func, true))
                        out(")")
                        if func.constfunc then out(" const") end
                    end
                    
                    out("\n{")
                    
                    -- asm code
                    out("\n\t__asm__\n\t(")
                    
                    -- prolog
                    if useNaked then
                        if useIntelASMSyntax then
                            out("\n\t\t\"push ebp\\n\\t\"")
                            out("\n\t\t\"mov ebp, esp\\n\\t\"")
                        else
                            out("\n\t\t\"pushl %%%%ebp\\n\\t\"")
                            out("\n\t\t\"movl %%%%esp, %%%%ebp\\n\\t\"")
                        end
                    end
                    
                    local stackAlignPushSize = func.stackCallPushSize
                    if useNaked then
                        stackAlignPushSize = stackAlignPushSize + (archPushSize*2) -- size of CALL's saved return pointer (EIP/RIP) & base pointer (EBP/RBP) saved above
                    end
                    
                    if saveAllRegistersForSomeReason then
                        if func.void or not func.longlong then
                            stackAlignPushSize = stackAlignPushSize + archPushSize -- Because of push edx
                        end
                        if func.void then
                            stackAlignPushSize = stackAlignPushSize + archPushSize -- Because of push eax
                        end

                        stackAlignPushSize = stackAlignPushSize + (archPushSize*4) -- Because of the push ECX/EBX/ESI/EDI that we always push below
                    end
                    
                    -- We do this after the push ebp & move ebp, esp but before the other pushes so we don't have to worry about resetting the stack correctly afterwards (as all our arguments & pops are directly next to each other without a gap until we've already reset the saved esp stack pointer and would no longer care [ebp][gap][other registers & arguments]call[registers & arguments pop/remove][reset stack][pop ebp])
                    if useStackAlignment then
                        local stackAlignOffset = (stackAlignmentSize - (stackAlignPushSize % stackAlignmentSize)) % stackAlignmentSize
                        if(stackAlignOffset ~= 0) then

                            if useIntelASMSyntax then
                                out("\n\t\t\"sub esp, %d\\n\\t\"", stackAlignOffset)
                            else
                                out("\n\t\t\"subl $%d, %%%%esp\\n\\t\"", stackAlignOffset)
                            end
                        end
                    end
                    
                    if saveAllRegistersForSomeReason then
                        -- TODO: Change this to a list of "volatile" & "non-volatile" registers and we must only push & pop the non-volatiles. This might make it more generic, aside from the void & longlong 32-bit crap.
                        -- save all registers that matter for the ABI
                        if useIntelASMSyntax then
                            if func.void or not func.longlong then out("\n\t\t\"push edx\\n\\t\"") end
                            if func.void then out("\n\t\t\"push eax\\n\\t\"") end
                            out("\n\t\t\"push ecx\\n\\t\"")
                            out("\n\t\t\"push ebx\\n\\t\"")
                            out("\n\t\t\"push esi\\n\\t\"")
                            out("\n\t\t\"push edi\\n\\t\"")
                        else
                            if func.void or not func.longlong then out("\n\t\t\"pushl %%%%edx\\n\\t\"") end
                            if func.void then out("\n\t\t\"pushl %%%%eax\\n\\t\"") end
                            out("\n\t\t\"pushl %%%%ecx\\n\\t\"")
                            out("\n\t\t\"pushl %%%%ebx\\n\\t\"")
                            out("\n\t\t\"pushl %%%%esi\\n\\t\"")
                            out("\n\t\t\"pushl %%%%edi\\n\\t\"")
                        end
                    end
                    
                    -- push all stack based arguments
                    local sizePushed = 0
                    -- TODO: If we reserve stack space & use mov instead of push we can generate the assembly in the same forward-order as the register arguments and not have to have this separate block that operates backwards, this could probably simplify this logic.
                    for k = #func.args, 1, -1 do
                        local arg = func.args[k]
                        if not arg.reg then
                            if k == 1 and func.thiscall and not isPOSIX then
                                assert(arg.size == 1)
                                if useIntelASMSyntax then
                                    out("\n\t\t\"push ecx\\n\\t\"\t\t\t// %s", arg.name)
                                else
                                    out("\n\t\t\"pushl %%%%ecx\\n\\t\"\t\t\t// %s", arg.name)
                                end
                                sizePushed = sizePushed + archPushSize
                            else
                                for p=archPushSize*arg.size-archPushSize, 0, -archPushSize do
                                    if useIntelASMSyntax then
                                        out("\n\t\t\"push [ebp+%d]\\n\\t\"\t\t// %s", arg.pos + p, arg.name)
                                    else
                                        out("\n\t\t\"pushl %d(%%%%ebp)\\n\\t\"\t\t// %s", arg.pos + p, arg.name)
                                    end
                                    sizePushed = sizePushed + archPushSize
                                end
                            end
                        end
                    end
                    
                    -- then move all register based arguments to their respective registers
                    local int_i = 1
                    local flt_i = 1
                    local usedRegisters = {}
                    for k, arg in ipairs(func.args) do
                        if arg.reg then
                            assert(arg.size == 1)
                            table.insert(usedRegisters, "\"" .. arg.reg .. "\"")
                            if k == 1 and func.thiscall and not isPOSIX then
                                if arg.reg ~= "ecx" then
                                    if useIntelASMSyntax then
                                        out("\n\t\t\"mov %s, ecx\\n\\t\t// %s\\n\\t\"", arg.reg, arg.name)
                                    else
                                        out("\n\t\t\"movl %%%%ecx, %%%%%s\\n\\t\t// %s\\n\\t\"", arg.reg, arg.name)
                                    end
                                else
                                    out("\n\t\t\t// %s has %s", arg.reg, arg.name)
                                end
                            else
                                if useIntelASMSyntax then
                                    out("\n\t\t\"mov %s, [ebp+%d]\\n\\t\"\t// %s", arg.reg, arg.pos, arg.name)
                                else
                                    out("\n\t\t\"movl %d(%%%%ebp), %%%%%s\\n\\t\"\t// %s", arg.pos, arg.reg, arg.name)
                                end
                            end
                        end
                    end
                    
                    -- finally call the function
                    if useIntelASMSyntax then
                        out("\n\t\t\"call %%0\\n\\t\"")
                    else
                        out("\n\t\t\"call *%%0\\n\\t\"")
                    end

                    -- if the function requires caller cleanup, increment the stack pointer here
                    if func.cleanup then
                        if func.memPassedPointer then
                            sizePushed = sizePushed - archPushSize
                        end
                        if sizePushed > 0 then
                            if useIntelASMSyntax then
                                out("\n\t\t\"add esp, %d\\n\\t\"", sizePushed)
                            else
                                out("\n\t\t\"addl $%d, %%%%esp\\n\\t\"", sizePushed)
                            end
                        end
                    end
                    
                    if saveAllRegistersForSomeReason then
                        -- restore all registers
                        if useIntelASMSyntax then
                            -- TODO: ALl these pops could be simplified with a function to generate them & accepting in the register names, plus then having a "epilogue" function
                            out("\n\t\t\"pop edi\\n\\t\"")
                            out("\n\t\t\"pop esi\\n\\t\"")
                            out("\n\t\t\"pop ebx\\n\\t\"")
                            out("\n\t\t\"pop ecx\\n\\t\"")
                            if func.void then out("\n\t\t\"pop eax\\n\\t\"") end
                            if func.void or not func.longlong then out("\n\t\t\"pop edx\\n\\t\"") end
                        else
                            out("\n\t\t\"popl %%%%edi\\n\\t\"")
                            out("\n\t\t\"popl %%%%esi\\n\\t\"")
                            out("\n\t\t\"popl %%%%ebx\\n\\t\"")
                            out("\n\t\t\"popl %%%%ecx\\n\\t\"")
                            if func.void then out("\n\t\t\"popl %%%%eax\\n\\t\"") end
                            if func.void or not func.longlong then out("\n\t\t\"popl %%%%edx\\n\\t\"") end
                        end
                    end
                    
                    -- epilog
                    if useNaked then
                        if useIntelASMSyntax then
                            out("\n\t\t\"mov esp, ebp\\n\\t\"")
                            out("\n\t\t\"pop ebp\\n\\t\"")
                            if func.stacksize > 0 and not isPOSIX then
                                out("\n\t\t\"ret %d\\n\\t\"", func.stacksize)
                            elseif func.memPassedPointer then -- TODO: May have to limit to SysVi386 ABI not sure if this is valid for Windows MSVC
                                out("\n\t\t\"ret %d\\n\\t\"", 4)
                            else
                                out("\n\t\t\"ret\\n\\t\"")
                            end
                        else
                            out("\n\t\t\"movl %%%%ebp, %%%%esp\\n\\t\"")
                            out("\n\t\t\"popl %%%%ebp\\n\\t\"")
                            if func.stacksize > 0 and not isPOSIX then
                                out("\n\t\t\"ret $%d\\n\\t\"", func.stacksize)
                            elseif func.memPassedPointer then -- TODO: May have to limit to SysVi386 ABI not sure if this is valid for Windows MSVC
                                out("\n\t\t\"ret $%d\\n\\t\"", 4)
                            else
                                out("\n\t\t\"ret\\n\\t\"")
                            end
                        end
                    end
                    
                    out("\n\t\t :: \"m\"(_func%d::func)", counter)
                    if recordClobberedRegisters and next(usedRegisters) then
                        out("\n\t\t : %s", table.concat(usedRegisters, ", "))
                    end
                    out("\n\t);")
                    
                    out("\n}\n\n")
                end
            end
        else
            -- variable definition
            local condVar = func.cond and not func.noop
            if condVar then out("#ifdef ZHL_OFFLINE_SCAN\nnamespace _condvar%d {\n#endif\n\n", counter) end
            if func.vtable then
                out("%s%s;\n\n", func:toString(), func.name)
                out([[namespace _var%d
{
    static VariableDefinition varObj("%s", "%s", &%s, false);
}

]], counter, func.name, csig(func.sig), func.name)
            elseif func.reference then
                out("%s*__ptr_%s;\n\n", func:toString(), func.name)
                out([[namespace _var%d
{
    static VariableDefinition varObj("%s", "%s", &__ptr_%s);
}

]], counter, func.name, csig(func.sig), func.name)
            elseif func.isOffsetVariable then
                out("%s%s;\n\n", func:toString(), func.name)
                out([[namespace _var%d
{
    static VariableDefinition varObj("%s", "%s", &%s, true, true);
}

]], counter, func.name, csig(func.sig), func.name)
            elseif func.instruction then
                out("%s%s;\n\n", func:toString(), func.name)
                out([[namespace _instruction%d
{
    static VariableDefinition varObj("%s", "%s", &%s, false);
}

]], counter, func.name, csig(func.sig), func.name)
            elseif func.noop then
                out([[namespace _noop%d
{
    static NoOpDefinition noOpObj("%s", "%s");
}

]], counter, func.name, csig(func.sig), func.name)
            else
                out("%s%s;\n\n", func:toString(), func.name)
                out([[namespace _var%d
{
    static VariableDefinition varObj("%s", "%s", &%s);
}

]], counter, func.name, csig(func.sig), func.name)
            end
            if condVar then out("#ifdef ZHL_OFFLINE_SCAN\n}\n#endif\n\n") end
        end
        if condDefsOpen then
            endCondDefs(false)
        elseif func.cond then
            out("#endif\n\n")
        end
        counter = counter + 1
    end
    if curSet then out("#endif // %s\n\n", funcSets[curSet].path:match("[^/]+/[^/]+$")) end
end

---------------------------------------------------------------
-- Global vars

local function writeGlobalVars(funcs, out)
    local groups, order = {}, {}
    for _,var in ipairs(funcs) do
        if not var.args and not var.noop and not var.redirect then
            local text
            if var.reference then
                text = string.format("\nextern LIBZHL_API %s*__ptr_%s;\n#define %s (*__ptr_%s)", var:toString(), var.name, var.name, var.name)
            else
                text = string.format("\nextern LIBZHL_API %s%s;", var:toString(), var.name)
            end
            local key = (var.cond or "").."\0"..text
            if not groups[key] then
                groups[key] = {text = text, cond = var.cond, sets = {}}
                order[#order+1] = groups[key]
            end
            groups[key].sets[var.set or 1] = true
        end
    end
    for _, g in ipairs(order) do
        local cond = joinCond(g.cond, setsCond(g.sets))
        if cond then out("\n#if %s", cond) end
        out("%s", g.text)
        if cond then out("\n#endif") end
    end
    out("\n");
end

local datestr = os.date()

-- .h
local f = fileWriter(outputH)
f(generatedFileComment)
f([[#pragma once

#pragma warning( disable : 4722 )

#define LIBZHL_API 
#define LIBZHL_DECLARED 

#ifdef SWIG
    #define LIBZHL_INTERFACE
    #define __stdcall
    #define LIBZHL_PLACEHOLDER {(void)0;}
    #define __attribute__(x)
#elif defined(_WIN32)
    #define LIBZHL_INTERFACE __declspec(novtable)
    __declspec(noreturn) inline void __cdecl __NOP() {}
    #define LIBZHL_PLACEHOLDER {__NOP();}
#elif defined(__linux__) || defined(__APPLE__)
    #define LIBZHL_INTERFACE
    #define LIBZHL_PLACEHOLDER {\
        _Pragma("GCC diagnostic push") \
        _Pragma("GCC diagnostic ignored \"-Wreturn-type\"") \
        (void)0; } \
        _Pragma("GCC diagnostic pop")
    #define __stdcall
#endif

]])

if globalPreCode then
    f("%s\n", globalPreCode)
end

if globalConstCode then
    writeStructDependencies(globalConstDependencies, f)
    f("%s\n", globalConstCode)
end

local sortedStructKeys = sortKeys(structs)

for _,k in ipairs(sortedStructKeys) do
    writeStruct(structs[k], f)
end
writeStruct(global, f)
writeGlobalVars(functions, f)

if globalPostCode then
    f("%s\n", globalPostCode)
end

f:close()

-- .cpp
f = fileWriter(outputCPP)
writeFunctionWrappers(functions, f)
f:close()
