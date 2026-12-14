#if defined(__linux__)

#include "HeapCounter.h"

#include <cerrno>
#include <cstddef>
#include <malloc.h>
#include <pthread.h>
#include <unistd.h>

// glibc's real allocator, called by the malloc replacements below
extern "C"
{
    void* __libc_malloc(size_t size);
    void* __libc_calloc(size_t count, size_t size);
    void* __libc_realloc(void* pointer, size_t size);
    void* __libc_memalign(size_t alignment, size_t size);
    void* __libc_pvalloc(size_t size);
    void __libc_free(void* pointer);
}

static bool countingActive = false;
static pthread_t countedThread;
static long long countedBytes = 0;

// True while counting, on the counted thread
static bool counts_this_thread()
{
    if (!countingActive) return false;

    return pthread_equal(pthread_self(), countedThread);
}

// Adds a new block to the count
static void count_new_block(void* block)
{
    if (block == nullptr) return;

    if (!counts_this_thread()) return;

    countedBytes += malloc_usable_size(block);
}

// Removes a freed block from the count
static void count_freed_block(void* block)
{
    if (block == nullptr) return;

    if (!counts_this_thread()) return;

    countedBytes -= malloc_usable_size(block);
}

extern "C" void* malloc(size_t size)
{
    void* block = __libc_malloc(size);

    count_new_block(block);

    return block;
}

extern "C" void* calloc(size_t count, size_t size)
{
    void* block = __libc_calloc(count, size);

    count_new_block(block);

    return block;
}

extern "C" void* realloc(void* oldBlock, size_t size)
{
    bool counted = counts_this_thread();

    size_t oldSize = (counted && oldBlock != nullptr) ? malloc_usable_size(oldBlock) : 0;

    void* newBlock = __libc_realloc(oldBlock, size);

    bool failed = newBlock == nullptr && size != 0;

    if (failed) return newBlock;

    if (!counted) return newBlock;

    countedBytes -= oldSize;

    if (newBlock != nullptr) countedBytes += malloc_usable_size(newBlock);

    return newBlock;
}

extern "C" void free(void* block)
{
    count_freed_block(block);

    __libc_free(block);
}

extern "C" void* memalign(size_t alignment, size_t size)
{
    void* block = __libc_memalign(alignment, size);

    count_new_block(block);

    return block;
}

extern "C" void* aligned_alloc(size_t alignment, size_t size)
{
    void* block = __libc_memalign(alignment, size);

    count_new_block(block);

    return block;
}

extern "C" int posix_memalign(void** result, size_t alignment, size_t size)
{
    bool powerOfTwo = alignment != 0 && (alignment & (alignment - 1)) == 0;

    if (!powerOfTwo || alignment % sizeof(void*) != 0) return EINVAL;

    void* block = __libc_memalign(alignment, size);

    if (block == nullptr) return ENOMEM;

    count_new_block(block);

    *result = block;

    return 0;
}

extern "C" void* valloc(size_t size)
{
    size_t pageSize = (size_t)sysconf(_SC_PAGESIZE);

    void* block = __libc_memalign(pageSize, size);

    count_new_block(block);

    return block;
}

extern "C" void* pvalloc(size_t size)
{
    void* block = __libc_pvalloc(size);

    count_new_block(block);

    return block;
}

void start_heap_counting()
{
    countedThread = pthread_self();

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
