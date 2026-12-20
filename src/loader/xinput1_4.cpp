// Windows Hyperspace loader
// Ships as a fake xinput1_4.dll that needs to be dropped into the gamefolder.
// Both linux and macOS allow dynamic library injection, on Windows we rely on
// DLL Search Order Hijacking - https://attack.mitre.org/techniques/T1574/001/
//
// The PE headers actually store their build version which the loader reads:
// <assemblyIdentity ... name="com.example.FTLGame" version="1.6.13.0"/>
// It will then use the version to load those dll's depending on the version
// Hyperspace.dll -> 1.6.9
// Hyperspace.1.6.12.x86.dll -> 1.6.12
// Hyperspace.1.6.13.x86.dll -> 1.6.13 & 1.6.14
// 
// The loader will also attempt to match the version in Hyperspace.<version>.x86.dll
// when it encounters a new version. Allows to easily add experimental/future builds.

#include <windows.h>
#include <string.h>

namespace
{

struct KnownVersion
{
    const char *version;
    const char *dll;
};

const KnownVersion KNOWN_VERSIONS[] = {
    {"1.6.9", "Hyperspace.dll"},
    {"1.6.12", "Hyperspace.1.6.12.x86.dll"},
    {"1.6.13", "Hyperspace.1.6.13.x86.dll"},
    {"1.6.14", "Hyperspace.1.6.13.x86.dll"}, // same signatures and layout as 1.6.13
};

// Anything starting from 1.6.22 is considered an unexpected update
const int UPDATE_VERSION[3] = {1, 6, 22};

// Check if the version matches UPDATE_VERSION or is even heigher
bool IsUnexpectedUpdate(const char *version)
{
    int parts[3] = {0, 0, 0};
    int index = 0;
    for (const char *p = version; *p && index < 3; ++p)
    {
        if (*p == '.')
        {
            ++index;
        }
        else
        {
            parts[index] = parts[index] * 10 + (*p - '0');
        }
    }
    for (int i = 0; i < 3; ++i)
    {
        if (parts[i] != UPDATE_VERSION[i]) return parts[i] > UPDATE_VERSION[i];
    }
    return true;
}

void ShowError(const char *text)
{
    MessageBoxA(nullptr, text, "Hyperspace", MB_OK | MB_ICONERROR);
}

// Finds needle in the first size bytes of haystack, the resource is not NUL-terminated
const char *Find(const char *haystack, const char *end, const char *needle)
{
    int needleLen = lstrlenA(needle);
    for (const char *p = haystack; end - p >= needleLen; ++p)
    {
        if (memcmp(p, needle, needleLen) == 0) return p;
    }
    return nullptr;
}

// Reads "1.6.13" from version="1.6.13.0" in the embedded manifest - Only false if not found correctly
bool ReadGameVersion(char *out, int outSize)
{
    HMODULE exe = GetModuleHandleA(nullptr);
    HRSRC res = FindResourceA(exe, MAKEINTRESOURCEA(1), MAKEINTRESOURCEA(24)); // RT_MANIFEST
    if (!res) return false;
    HGLOBAL handle = LoadResource(exe, res);
    const char *text = handle ? static_cast<const char*>(LockResource(handle)) : nullptr;
    if (!text) return false;
    const char *end = text + SizeofResource(exe, res);

    const char *identity = Find(text, end, "<assemblyIdentity");
    if (!identity) return false;
    const char *identityEnd = Find(identity, end, ">");
    if (!identityEnd) return false;
    const char *version = Find(identity, identityEnd, "version=\"");
    if (!version) return false;
    version += 9;

    // Only <major>.<middle>.<minor>
    int len = 0;
    int dots = 0;
    for (const char *p = version; p < identityEnd && *p != '"'; ++p)
    {
        if (*p == '.' && ++dots == 3) break;
        if ((*p < '0' || *p > '9') && *p != '.') return false;
        if (len + 1 >= outSize) return false;
        out[len++] = *p;
    }
    out[len] = '\0';
    return dots >= 2;
}

bool GameFolder(char *out, int outSize)
{
    DWORD len = GetModuleFileNameA(nullptr, out, outSize);
    if (len == 0 || len >= static_cast<DWORD>(outSize)) return false;
    while (len > 0 && out[len - 1] != '\\' && out[len - 1] != '/') --len;
    out[len] = '\0';
    return len > 0;
}

bool FileExists(const char *path)
{
    DWORD attributes = GetFileAttributesA(path);
    return attributes != INVALID_FILE_ATTRIBUTES && !(attributes & FILE_ATTRIBUTE_DIRECTORY);
}

void LoadHyperspace()
{
    char message[1024];

    char version[32];
    if (!ReadGameVersion(version, sizeof(version)))
    {
        ShowError("Hyperspace could not read the FTL version from FTLGame.exe, Hyperspace is not loaded.");
        return;
    }

    char folder[MAX_PATH];
    if (!GameFolder(folder, sizeof(folder)))
    {
        ShowError("Hyperspace could not find the folder of FTLGame.exe, Hyperspace is not loaded.");
        return;
    }

    char path[MAX_PATH * 2];
    wsprintfA(path, "%sHyperspace.%s.x86.dll", folder, version);
    if (!FileExists(path))
    {
        const char *dll = nullptr;
        for (const KnownVersion &known : KNOWN_VERSIONS)
        {
            if (lstrcmpA(known.version, version) == 0) dll = known.dll;
        }
        if (!dll && IsUnexpectedUpdate(version))
        {
            wsprintfA(message, "Oops, seems like SubsetGames pushed an update. Please quickly inform the FTL: Hyperspace Developers! (or Dino)" "\n\nFTL %s, Hyperspace is not loaded.", version);
            ShowError(message);
            return;
        }
        if (!dll)
        {
            wsprintfA(message, "Hyperspace does not support FTL %s.\n\nNo Hyperspace.%s.x86.dll found in\n%s\n\nHyperspace is not loaded.", version, version, folder);
            ShowError(message);
            return;
        }
        wsprintfA(path, "%s%s", folder, dll);
        if (!FileExists(path))
        {
            wsprintfA(message, "FTL %s needs %s, it is missing from\n%s\n\nHyperspace is not loaded.", version, dll, folder);
            ShowError(message);
            return;
        }
    }

    if (!LoadLibraryA(path))
    {
        wsprintfA(message, "Windows could not load\n%s\n(error %lu)\n\nHyperspace is not loaded.", path, GetLastError());
        ShowError(message);
    }
}

} // namespace

extern "C" BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID)
{
    // Ensure Hyperspace in only loaded once!
    if (reason == DLL_PROCESS_ATTACH) LoadHyperspace();
    return TRUE;
}
