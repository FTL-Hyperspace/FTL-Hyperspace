#include "DefinitionsModule.h"

#include "SigScan.h"
#include "zhl_internal.h"

#include <cstring>

extern "C" ZHLSCAN_EXPORT int zhlscan_run(unsigned char* code, size_t length, uint64_t codeVa,
                                         unsigned char* image, size_t imageLength, uint64_t imageVa,
                                         const char* logPath, char* error, size_t errorSize)
{
    SigScan::InitFromBuffer(code, length, (uintptr_t)codeVa, image, imageLength, (uintptr_t)imageVa);
    ZHL::SetLogPath(logPath);

    if (ZHL::Definition::Init())
    {
        return 1;
    }
    strncpy(error, ZHL::Definition::GetLastError(), errorSize - 1);
    error[errorSize - 1] = '\0';
    return 0;
}
