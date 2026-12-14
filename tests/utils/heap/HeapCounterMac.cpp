#ifdef __APPLE__

#include "HeapCounter.h"

#include <malloc/malloc.h>
#include <pthread.h>
#include <unordered_map>

// macOS calls malloc_logger on every malloc, free and realloc
extern "C"
{
    typedef void (malloc_logger_t)(uint32_t type, uintptr_t zone, uintptr_t argument, uintptr_t size, uintptr_t result, uint32_t framesToSkip);

    extern malloc_logger_t* malloc_logger;
}

static const uint32_t MALLOC_LOG_ALLOCATE = 2;
static const uint32_t MALLOC_LOG_DEALLOCATE = 4;

static pthread_t countedThread;
static long long countedBytes = 0;
static std::unordered_map<uintptr_t, size_t>* countedBlocks = nullptr;
static malloc_logger_t* previousMallocLogger = nullptr;
static bool insideHeapCounter = false;

// Adds a new block and its size to the count
static void remember_new_block(uintptr_t pointer)
{
    if (pointer == 0) return;

    size_t size = malloc_size(reinterpret_cast<void*>(pointer));

    (*countedBlocks)[pointer] = size;

    countedBytes += size;
}

// Removes a freed block from the count, also blocks allocated before counting started
static void forget_freed_block(uintptr_t pointer)
{
    if (pointer == 0) return;

    auto found = countedBlocks->find(pointer);

    if (found == countedBlocks->end())
    {
        countedBytes -= malloc_size(reinterpret_cast<void*>(pointer));
        return;
    }

    countedBytes -= found->second;

    countedBlocks->erase(found);
}

// Counts a block moved by realloc, only if the old block was counted
static void count_reallocated_block(uintptr_t oldPointer, uintptr_t newPointer)
{
    if (oldPointer == 0)
    {
        remember_new_block(newPointer);
        return;
    }

    auto found = countedBlocks->find(oldPointer);

    bool oldWasCounted = found != countedBlocks->end() && found->second > 0;

    if (found != countedBlocks->end())
    {
        countedBytes -= found->second;

        countedBlocks->erase(found);
    }

    if (newPointer == 0) return;

    if (!oldWasCounted)
    {
        (*countedBlocks)[newPointer] = 0;
        return;
    }

    remember_new_block(newPointer);
}

// malloc_logger hook. Counts events from the counted thread only, and skips its own allocations
static void record_heap_event(uint32_t type, uintptr_t zone, uintptr_t argument, uintptr_t size, uintptr_t result, uint32_t framesToSkip)
{
    if (previousMallocLogger != nullptr)
    {
        previousMallocLogger(type, zone, argument, size, result, framesToSkip);
    }

    if (!pthread_equal(pthread_self(), countedThread)) return;

    if (insideHeapCounter) return;

    insideHeapCounter = true;

    bool allocates = (type & MALLOC_LOG_ALLOCATE) != 0;
    bool frees = (type & MALLOC_LOG_DEALLOCATE) != 0;

    if (allocates && frees)
    {
        count_reallocated_block(argument, result);
    }
    else if (frees)
    {
        forget_freed_block(argument);
    }
    else if (allocates)
    {
        remember_new_block(result);
    }

    insideHeapCounter = false;
}

void start_heap_counting()
{
    countedThread = pthread_self();

    countedBytes = 0;

    countedBlocks = new std::unordered_map<uintptr_t, size_t>();

    countedBlocks->reserve(1 << 16);

    previousMallocLogger = malloc_logger;

    malloc_logger = record_heap_event;
}

long long counted_heap_bytes()
{
    return countedBytes;
}

void stop_heap_counting()
{
    malloc_logger = previousMallocLogger;

    delete countedBlocks;

    countedBlocks = nullptr;
}

#endif
