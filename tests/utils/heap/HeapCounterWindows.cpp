#ifdef _WIN32

#include "HeapCounter.h"

#include <windows.h>
#include <cstring>

typedef void* (__cdecl* malloc_function)(size_t size);
typedef void* (__cdecl* calloc_function)(size_t count, size_t size);
typedef void* (__cdecl* realloc_function)(void* block, size_t size);
typedef void (__cdecl* free_function)(void* block);
typedef size_t (__cdecl* msize_function)(void* block);

static malloc_function originalMalloc = nullptr;
static calloc_function originalCalloc = nullptr;
static realloc_function originalRealloc = nullptr;
static free_function originalFree = nullptr;
static msize_function blockSize = nullptr;

static bool countingActive = false;
static DWORD countedThread = 0;
static long long countedBytes = 0;

// True while counting, on the counted thread
static bool counts_this_thread()
{
    if (!countingActive) return false;

    return GetCurrentThreadId() == countedThread;
}

// malloc that adds the new block to the count
static void* __cdecl counted_malloc(size_t size)
{
    void* block = originalMalloc(size);

    if (block != nullptr && counts_this_thread()) countedBytes += blockSize(block);

    return block;
}

// calloc that adds the new block to the count
static void* __cdecl counted_calloc(size_t count, size_t size)
{
    void* block = originalCalloc(count, size);

    if (block != nullptr && counts_this_thread()) countedBytes += blockSize(block);

    return block;
}

// realloc that swaps the old block's size for the new one's
static void* __cdecl counted_realloc(void* oldBlock, size_t size)
{
    bool counted = counts_this_thread();

    size_t oldSize = (counted && oldBlock != nullptr) ? blockSize(oldBlock) : 0;

    void* newBlock = originalRealloc(oldBlock, size);

    bool failed = newBlock == nullptr && size != 0;

    if (failed || !counted) return newBlock;

    countedBytes -= oldSize;

    if (newBlock != nullptr) countedBytes += blockSize(newBlock);

    return newBlock;
}

// free that removes the block from the count
static void __cdecl counted_free(void* block)
{
    if (block != nullptr && counts_this_thread()) countedBytes -= blockSize(block);

    originalFree(block);
}

// The counted version of a msvcrt function, or nullptr if it isn't counted
static void* counted_replacement(const char* functionName)
{
    if (strcmp(functionName, "malloc") == 0) return reinterpret_cast<void*>(counted_malloc);
    if (strcmp(functionName, "calloc") == 0) return reinterpret_cast<void*>(counted_calloc);
    if (strcmp(functionName, "realloc") == 0) return reinterpret_cast<void*>(counted_realloc);
    if (strcmp(functionName, "free") == 0) return reinterpret_cast<void*>(counted_free);

    return nullptr;
}

// Points one import table entry at a replacement
static void replace_import_entry(void** entry, void* replacement)
{
    DWORD oldProtection = 0;

    VirtualProtect(entry, sizeof(void*), PAGE_READWRITE, &oldProtection);

    *entry = replacement;

    VirtualProtect(entry, sizeof(void*), oldProtection, &oldProtection);
}

// Points a module's msvcrt malloc, calloc, realloc and free imports at the counted versions
static void redirect_runtime_imports(HMODULE module)
{
    unsigned char* base = reinterpret_cast<unsigned char*>(module);

    IMAGE_DOS_HEADER* dosHeader = reinterpret_cast<IMAGE_DOS_HEADER*>(base);
    IMAGE_NT_HEADERS* ntHeaders = reinterpret_cast<IMAGE_NT_HEADERS*>(base + dosHeader->e_lfanew);

    IMAGE_DATA_DIRECTORY importDirectory = ntHeaders->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];

    if (importDirectory.VirtualAddress == 0) return;

    IMAGE_IMPORT_DESCRIPTOR* descriptor = reinterpret_cast<IMAGE_IMPORT_DESCRIPTOR*>(base + importDirectory.VirtualAddress);

    for (; descriptor->Name != 0; ++descriptor)
    {
        const char* libraryName = reinterpret_cast<const char*>(base + descriptor->Name);

        if (_stricmp(libraryName, "msvcrt.dll") != 0) continue;

        if (descriptor->OriginalFirstThunk == 0) continue;

        IMAGE_THUNK_DATA* nameThunk = reinterpret_cast<IMAGE_THUNK_DATA*>(base + descriptor->OriginalFirstThunk);
        IMAGE_THUNK_DATA* addressThunk = reinterpret_cast<IMAGE_THUNK_DATA*>(base + descriptor->FirstThunk);

        for (; nameThunk->u1.AddressOfData != 0; ++nameThunk, ++addressThunk)
        {
            if (IMAGE_SNAP_BY_ORDINAL(nameThunk->u1.Ordinal)) continue;

            IMAGE_IMPORT_BY_NAME* import = reinterpret_cast<IMAGE_IMPORT_BY_NAME*>(base + nameThunk->u1.AddressOfData);

            void* replacement = counted_replacement(reinterpret_cast<const char*>(import->Name));

            if (replacement == nullptr) continue;

            replace_import_entry(reinterpret_cast<void**>(&addressThunk->u1.Function), replacement);
        }
    }
}

// Redirects the game and Hyperspace imports to the counted versions, once
static void install_heap_counting()
{
    if (originalMalloc != nullptr) return;

    HMODULE runtime = GetModuleHandleA("msvcrt.dll");

    originalMalloc = reinterpret_cast<malloc_function>(GetProcAddress(runtime, "malloc"));
    originalCalloc = reinterpret_cast<calloc_function>(GetProcAddress(runtime, "calloc"));
    originalRealloc = reinterpret_cast<realloc_function>(GetProcAddress(runtime, "realloc"));
    originalFree = reinterpret_cast<free_function>(GetProcAddress(runtime, "free"));
    blockSize = reinterpret_cast<msize_function>(GetProcAddress(runtime, "_msize"));

    HMODULE gameModule = GetModuleHandleA(nullptr);

    HMODULE hyperspaceModule = nullptr;

    GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCSTR>(&install_heap_counting), &hyperspaceModule);

    redirect_runtime_imports(gameModule);

    redirect_runtime_imports(hyperspaceModule);
}

void start_heap_counting()
{
    install_heap_counting();

    countedThread = GetCurrentThreadId();

    countedBytes = 0;

    countingActive = true;
}

long long counted_heap_bytes()
{
    return countedBytes;
}

void stop_heap_counting()
{
    countingActive = false;
}

#endif
