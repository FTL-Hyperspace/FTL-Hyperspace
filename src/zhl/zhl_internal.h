#pragma once

#include "zhl.h"
#include <cstdint>
#include <cstring>

// Bridges of declared virtual functions need their own entry point
#ifdef __clang__
    #define ZHL_NO_TAIL_CALL __attribute__((disable_tail_calls, noinline))
#else
    #define ZHL_NO_TAIL_CALL __attribute__((optimize("no-optimize-sibling-calls"), noinline))
#endif

namespace ZHL
{

// Shared by zhl_definitions.cpp (definition loading) and zhl.cpp (hooks).
void Log(const char *format, ...);

// Address of a member function, or of the bridge when virtual
template <class T, class B> void *MemberAddress(T pmf, B bridge)
{
	uintptr_t words[2];
	memcpy(words, &pmf, sizeof(words));
#if defined(__aarch64__) || defined(__arm__)
	bool isVirtual = words[1] & 1;
#else
	bool isVirtual = words[0] & 1;
#endif
	if (isVirtual)
		memcpy(words, &bridge, sizeof(words));
	return (void*)words[0];
}
const char *ConvertToUniqueName(char *dst, size_t size, const char *name, const char *type);

class Definition
{
public:
	static int Init();
	static const char *GetLastError();
	static Definition *Find(const char *name);

protected:
	static void Add(const char *name, Definition *def);
	// Registers an extra lookup key for a definition already passed to Add.
	static void AddAlias(const char *name, Definition *def);

public:
	virtual int Load() = 0;
	virtual int Apply() { return 1; }

#ifdef ZHL_OFFLINE_SCAN
	// #if condition, NULL for none
	const char *_cond = NULL;
#endif
};

#ifdef ZHL_OFFLINE_SCAN
// Sets the #if condition of the following definitions, NULL ends it
class OfflineCondition
{
public:
	OfflineCondition(const char *cond);
};
#endif


//=================================================================================================

class FunctionDefinition : public Definition
{
private:
	// _name is the plain name plus the mangled signature, and is the key hooks
	// match on. _plainName is the bare "Class::function": what messages quote,
	// and what Install() checks to tell a wrong signature from a missing name.
	char _name[512];
	char _plainName[256];

	char _sig[512];
	const short *_argdata;
	int _nArgs;
	void **_outFunc;
	void *_address;

	unsigned int _flags;

private:
	void SetName(const char *name, const char *type);

public:
	FunctionDefinition(const char *name, const std::type_info &type, const char *sig, const short *argdata, int nArgs, unsigned int flags, void **outfunc);

	virtual int Load();

#ifdef __i386__
#ifdef _WIN32
	bool IsThiscall() const {return (_flags & 1) != 0;}
#else // TODO: Might be able to remove this if the lua parser never generates the flag 1 for Linux calls
    bool IsThiscall() const {return false;}
#endif // _WIN32
	bool NeedsCallerCleanup() const {return (_flags & 2) != 0;}
	bool IsVoid() const {return (_flags & 4) != 0;}
	bool IsLongLong() const {return (_flags & 8) != 0;}
	bool isMemPassedStructPointer() const { return (_flags & 16) != 0;}
#endif // __i386__
	bool IsNoHook() const { return (_flags & 64) != 0; }
	// Declared: address known at link time
	bool IsDeclared() const { return (_flags & 128) != 0; }

	const short *GetArgData() const {return _argdata;}
	int GetArgCount() const {return _nArgs;}
	void *GetAddress() const {return _address;}
};

//=================================================================================================

class VariableDefinition : public Definition
{
private:
	void *_outVar;
	const char *_name;
	const char *_sig;
	const bool _useValue;
	const bool _useOffset;

public:
	VariableDefinition(const char *name, const char *sig, void *outvar, bool useValue = true, bool useOffset = false) :
        _name(name),
        _sig(sig),
        _outVar(outvar),
        _useValue(useValue),
        _useOffset(useOffset)
    {
        Add(_name, this);
    }

	virtual int Load();
};

//=================================================================================================

class NoOpDefinition : public Definition
{
private:
	const char *_name;
	const char *_sig;

public:
	NoOpDefinition(const char *name, const char *sig) :
        _name(name),
        _sig(sig)
    {
        Add(_name, this);
    }

	virtual int Load();
};

//=================================================================================================

// Writes a function into a vtable slot ('#' or '#[N]')
class OverrideDefinition : public Definition
{
private:
	char _name[512];
	char _plainName[256];
	char _key[528];
	const char *_sig;
	void **_slot;
	int _index;

public:
	OverrideDefinition(const char *name, const std::type_info &type, const char *sig);

	virtual int Load();
	virtual int Apply();
};

//=================================================================================================

class RedirectDefinition : public Definition
{
public:
	enum Mode { FUNC_MODE, SIG_MODE, REL_MODE };

private:
	const char *_name;
	const char *_sig;
	Mode _mode;
	const char *_target;
	uintptr_t _address;
	uintptr_t _targetAddress;

public:
	RedirectDefinition(const char *name, const char *sig, Mode mode, const char *target) :
        _name(name),
        _sig(sig),
        _mode(mode),
        _target(target),
        _address(0),
        _targetAddress(0)
    {
        Add(_name, this);
    }

	virtual int Load();
	virtual int Apply();
};

}
