// ZHL definition loading: resolves every FunctionDefinition / VariableDefinition /
// NoOpDefinition registered by the generated FTLGame*.cpp against the code
// section SigScan was initialised with. Contains no hook or platform code so it
// can also be linked into the offline signature scanner (libzhlgen/zhlscan).

#include "zhl_internal.h"
#include "SigScan.h"
#include <unordered_map>
#include <string>
#include <cstdarg>
#include <cstring>
#include <inttypes.h>

#ifdef ZHL_OFFLINE_SCAN
    // The scanned code lives in a writable buffer; no page protection to lift.
    #define MEMPROT_SAVE_PROT(NAME)
    #define MEMPROT_PAGESIZE()
    #define MEMPROT_UNPROTECT(ADDRESS, SIZE, OLDPROT)
    #define MEMPROT_REPROTECT(ADDRESS, SIZE, OLDPROT)
#else
    #include "helpers/PALMemoryProtection.h"
#endif

#if UINTPTR_MAX == 0xffffffff
    #define PTR_PRINT_F "0x%08" PRIxPTR
#else
    #define PTR_PRINT_F "0x%016" PRIxPTR
#endif

using namespace ZHL;

static const char *g_logPath = NULL;
static FILE *g_hookLog = NULL;

void ZHL::SetLogPath(const char *logPath)
{
	g_logPath = logPath;
	if(g_hookLog)
	{
		fclose(g_hookLog);
		g_hookLog = NULL;
	}
}

//#define HOOK_LOG
void ZHL::Log(const char *format, ...)
{
	if(!g_logPath) return;
	if(!g_hookLog) g_hookLog = std::fopen(g_logPath, "w");
	if(!g_hookLog) return;



	va_list va;
	va_start(va, format);
	vfprintf(g_hookLog, format, va);
	fflush(g_hookLog);
	va_end(va);
}

// Builds the key a definition is registered under and a hook looks up: the plain
// name followed by the mangled signature, so overloads stay apart. Reads type in
// place; the 128-byte copy this used to make cut the signature at 127 characters,
// which would give two signatures differing only past the cut the same key.
const char *ZHL::ConvertToUniqueName(char *dst, size_t Size, const char *name, const char *type)
{
	const char *p = type;
	if (p[0] == '.')
	{
		++p;
		if (p[0] == 'P' && p[1] == '8')
		{
			p += 2;
			while (p[0] && (p[0] != '@' || p[1] != '@'))
			{
				++p;
			}
		}
	}

	// Safely concatenate (truncate if needed)
	int written = snprintf(dst, Size, "%s%s", name, p);
	if (written < 0 || (size_t)written >= Size)
	{
		dst[Size - 1] = '\0'; // Ensure null-termination
		// Two signatures that only differ past the cut would now share a key.
		Log("Warning: unique name for %s truncated to %zu bytes\n", name, Size - 1);
	}
	return dst;
}


//================================================================================
// Definition

static std::vector<Definition*> &Defs()
{
	static std::vector<Definition*> defs;
	return defs;
}

static std::unordered_map<std::string, Definition*> &DefsByName()
{
	static std::unordered_map<std::string, Definition*> defsByName;
	return defsByName;
}

static char g_defLastError[1024] = {0};

const char *Definition::GetLastError() {return g_defLastError;}

void FunctionDefinition::SetName(const char *name, const char *type)
{
	ConvertToUniqueName(_name, sizeof(_name), name, type);
}

#ifdef ZHL_OFFLINE_SCAN
static const char *s_offlineCond = NULL;

OfflineCondition::OfflineCondition(const char *cond)
{
	s_offlineCond = cond;
}

// Conditional definitions are logged between "If" and "Endif" and don't stop the scan
static int RunConditional(Definition *def, int (Definition::*step)())
{
	if(!def->_cond) return (def->*step)();
	Log("If %s\n", def->_cond);
	int ok = (def->*step)();
	if(!ok) Log("Not found: %s\n", Definition::GetLastError());
	Log("Endif\n");
	return ok ? 1 : -1;
}
#endif

int Definition::Init()
{
	SigScan::Init();

#ifdef ZHL_OFFLINE_SCAN
	std::vector<bool> loaded;
	for(auto it = Defs().begin() ; it != Defs().end() ; ++it)
	{
		int ok = RunConditional(*it, &Definition::Load);
		if(!ok) return 0;
		loaded.push_back(ok > 0);
	}
	for(size_t i = 0 ; i < Defs().size() ; ++i)
	{
		if(loaded[i] && !RunConditional(Defs()[i], &Definition::Apply)) return 0;
	}
#else
	for(auto it = Defs().begin() ; it != Defs().end() ; ++it)
	{
		if(!(*it)->Load()) return 0;
	}
	for(auto it = Defs().begin() ; it != Defs().end() ; ++it)
	{
		if(!(*it)->Apply()) return 0;
	}
#endif
	return 1;
}

Definition *Definition::Find(const char *name)
{
	auto it = DefsByName().find(name);
	if(it != DefsByName().end())
		return (*it).second;
	else
		return NULL;
}

void Definition::Add(const char *name, Definition *def)
{
#ifdef ZHL_OFFLINE_SCAN
	def->_cond = s_offlineCond;
#endif
	Defs().push_back(def);
	AddAlias(name, def);
}

void Definition::AddAlias(const char *name, Definition *def)
{
	// insert() keeps the incumbent, so when several definitions share a key the
	// first one registered stays reachable and the rest are shadowed.
	DefsByName().insert(std::pair<std::string, Definition*>(name, def));
}



//================================================================================
// VariableDefinition


int VariableDefinition::Load()
{
	SigScan sig(_sig);
	if(!sig.Scan())
	{
		snprintf(g_defLastError, 1024, "Failed to find value for variable %s, address could not be found", _name);
		return 0;
	}

	if(sig.GetMatchCount() == 0)
	{
		snprintf(g_defLastError, 1024, "Failed to find address for variable %s, no capture in input signature", _name);
		return 0;
	}

	const SigScan::Match &m = sig.GetMatch();
	if(_useOffset)
    {
        /* Instruction Pointer relative addressing
         * Determine real address of variable match
         * RIP + var = real addr
         * During execution (E|R)IP would be at the next instruction so instead we add the length of the match
         * NOTE: This means it is only possible to match a variable with offset computation that is at the END of the instruction bytes
         * i.e., operands that can take two memory addresses, only the second memory address (end of the bytes of the instruction) can be matched.
         */
        uintptr_t valueVar = 0;
        memcpy(&valueVar, m.address, m.length);
        uintptr_t realAddr = (uintptr_t) m.address;
        realAddr += m.length;
        realAddr += valueVar;
        *(void**)_outVar = (void*) realAddr;
    }
	else if(_useValue)
        memcpy(_outVar, m.address, m.length);
    else
        *(void**)_outVar = (void*)m.address;

	Log("Found value for %s: " PTR_PRINT_F ", scan " PTR_PRINT_F ", dist %d\n",
		_name, *((uintptr_t*) _outVar), (uintptr_t)sig.GetAddress(), sig.GetDistance());

	return 1;
}

//================================================================================
// NoOpDefinition


int NoOpDefinition::Load()
{
	SigScan sig(_sig);
	if(!sig.Scan())
	{
		snprintf(g_defLastError, 1024, "Failed to find match for no-op region %s, address could not be found", _name);
		return 0;
	}

	if(sig.GetMatchCount() == 0)
	{
		snprintf(g_defLastError, 1024, "Failed to find match for no-op region %s, no capture in input signature", _name);
		return 0;
	}

	const SigScan::Match &m = sig.GetMatch();
	
	uintptr_t ptrToCode = (uintptr_t) m.address;
    const size_t noopingSize = sizeof(uint8_t) * m.length;
    MEMPROT_SAVE_PROT(dwOldProtect);
    MEMPROT_PAGESIZE();
    MEMPROT_UNPROTECT(ptrToCode, noopingSize, dwOldProtect);
    for(unsigned int i = 0; i < m.length; i++)
    {
        *(uint8_t*)(ptrToCode++) = 0x90;
    }
    MEMPROT_REPROTECT(ptrToCode, noopingSize, dwOldProtect);

	Log("Found address for %s: " PTR_PRINT_F ", wrote NOP's for %d bytes, dist %d\n", _name, (uintptr_t) m.address, m.length, sig.GetDistance());

	return 1;
}

//================================================================================
// RedirectDefinition

int RedirectDefinition::Load()
{
	SigScan sig(_sig);
	if(!sig.Scan())
	{
		snprintf(g_defLastError, 1024, "Failed to find address for redirect %s", _name);
		return 0;
	}
	_address = sig.GetAddress<uintptr_t>();

	if(_mode == SIG_MODE)
	{
		SigScan targetSig(_target);
		if(!targetSig.Scan())
		{
			snprintf(g_defLastError, 1024, "Failed to find target %s for redirect %s", _target, _name);
			return 0;
		}
		_targetAddress = targetSig.GetAddress<uintptr_t>();
	}
	else if(_mode == REL_MODE)
	{
		// rel32 of a 5 byte JMP
		_targetAddress = _address + 5 + (intptr_t)strtoll(_target, NULL, 0);
	}

	return 1;
}

int RedirectDefinition::Apply()
{
	if(_mode == FUNC_MODE)
	{
		FunctionDefinition *def = dynamic_cast<FunctionDefinition*>(Find(_target));
#ifdef ZHL_OFFLINE_SCAN
		// Declared targets have no address offline
		if(def && def->IsDeclared())
		{
			Log("Redirect %s -> %s (declared)\n", _name, _target);
			return 1;
		}
#endif
		if(!def || !def->GetAddress())
		{
			snprintf(g_defLastError, 1024, "Failed to find target function %s for redirect %s", _target, _name);
			return 0;
		}
		_targetAddress = (uintptr_t)def->GetAddress();
	}

	intptr_t rel8 = (intptr_t)(_targetAddress - (_address + 2));
	intptr_t rel32 = (intptr_t)(_targetAddress - (_address + 5));
	uint8_t *code = (uint8_t*)_address;
	size_t size;
	if(rel8 >= INT8_MIN && rel8 <= INT8_MAX)
		size = 2;
	else if(rel32 >= INT32_MIN && rel32 <= INT32_MAX)
		size = 5;
	else
	{
		snprintf(g_defLastError, 1024, "Target of redirect %s is out of rel32 range", _name);
		return 0;
	}

	MEMPROT_SAVE_PROT(dwOldProtect);
	MEMPROT_PAGESIZE();
	MEMPROT_UNPROTECT(code, size, dwOldProtect);
	if(size == 2)
	{
		code[0] = 0xEB;
		code[1] = (uint8_t)rel8;
	}
	else
	{
		code[0] = 0xE9;
		*reinterpret_cast<int32_t*>(code + 1) = (int32_t)rel32;
	}
	MEMPROT_REPROTECT(code, size, dwOldProtect);

	Log("Redirected %s: " PTR_PRINT_F " -> " PTR_PRINT_F "\n", _name, _address, _targetAddress);

	return 1;
}

//================================================================================
// OverrideDefinition

OverrideDefinition::OverrideDefinition(const char *name, const std::type_info &type, const char *sig) :
	_sig(sig),
	_slot(NULL),
	_index(-1)
{
	ConvertToUniqueName(_name, sizeof(_name), name, type.name());
	snprintf(_plainName, sizeof(_plainName), "%s", name);
	// Own key, so it doesn't shadow the function
	snprintf(_key, sizeof(_key), "override %s", _name);
	Add(_key, this);
}

int OverrideDefinition::Load()
{
	SigScan sig(_sig);
	if(!sig.Scan() || !sig.GetSlot())
	{
		snprintf(g_defLastError, 1024, "Failed to find the vtable slot to override with %s", _plainName);
		return 0;
	}
	_slot = (void**)sig.GetSlot();
	_index = sig.GetDistance();
	return 1;
}

int OverrideDefinition::Apply()
{
	FunctionDefinition *def = dynamic_cast<FunctionDefinition*>(Find(_name));
	if(!def)
	{
		snprintf(g_defLastError, 1024, "Failed to override vtable slot %d: no function %s matches the type it declares", _index, _plainName);
		return 0;
	}

#ifdef ZHL_OFFLINE_SCAN
	Log("Override slot %d: %s (was %08x)\n", _index, _plainName, *(uint32_t*)_slot);
#else
	void *address = def->GetAddress();
	if(!address)
	{
		snprintf(g_defLastError, 1024, "Failed to override vtable slot %d: %s has no address", _index, _plainName);
		return 0;
	}
	void *old = *_slot;
	MEMPROT_SAVE_PROT(dwOldProtect);
	MEMPROT_PAGESIZE();
	MEMPROT_UNPROTECT(_slot, sizeof(void*), dwOldProtect);
	*_slot = address;
	MEMPROT_REPROTECT(_slot, sizeof(void*), dwOldProtect);
	Log("Override slot %d: %s " PTR_PRINT_F " -> " PTR_PRINT_F "\n", _index, _plainName, (uintptr_t)old, (uintptr_t)address);
#endif
	return 1;
}

//================================================================================
// FunctionDefinition

FunctionDefinition::FunctionDefinition(const char *name, const std::type_info &type, const char* sig, const short *argdata, int nArgs, unsigned int flags, void **outfunc)
{
    _argdata = argdata;
    _nArgs = nArgs;
    _flags = flags;
    _outFunc = outfunc;



    SetName(name, type.name());
    snprintf(_plainName, sizeof(_plainName), "%s", name);
    strcpy(_sig, sig);

    // Registered under both keys: the signature-qualified one that hooks match
    // on, and the plain name, which Install() consults only to tell a wrong
    // signature apart from a name that does not exist at all.
    Add(_plainName, this);
    AddAlias(_name, this);

}

int FunctionDefinition::Load()
{
	if(IsDeclared())
	{
		// Declared: no scan
		_address = *_outFunc;
		Log("Declared %s: " PTR_PRINT_F "\n", _plainName, (uintptr_t)_address);
		return 1;
	}

	SigScan sig = SigScan(_sig);

	if(!sig.Scan())
	{
	#ifdef _WIN32
		if (strncmp(_plainName, "AchievementTracker::", 20) == 0)
		{
			snprintf(g_defLastError, 1024, "Failed to find address for function %s\n\nFTL has most likely not been downgraded. If you got FTL from Steam, please run downgrade.bat in your FTL folder and then run FTLGame.exe again. If you obtained FTL elsewhere, please read the Hyperspace instructions for downgrading FTL.", _plainName);
			return 0;
		}
	#endif // _WIN32
		snprintf(g_defLastError, 1024, "Failed to find address for function %s", _plainName);
		return 0;
	}

	_address = sig.GetAddress<void*>();
	*_outFunc = _address;
	// The type lets the signature check compare against the binary's symbol.
	// _name is the plain name followed by it. A noHook definition only pins an
	// address, so its placeholder type is left out.
	if(IsNoHook())
		Log("Found address for %s: " PTR_PRINT_F ", dist %d\n", _plainName, (uintptr_t)_address, sig.GetDistance());
	else
		Log("Found address for %s: " PTR_PRINT_F ", dist %d, type %s\n", _plainName, (uintptr_t)_address, sig.GetDistance(), _name + strlen(_plainName));

	return 1;
}

