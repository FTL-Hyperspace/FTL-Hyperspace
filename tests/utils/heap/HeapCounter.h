#pragma once

// Starts counting heap bytes on the current thread, from 0
void start_heap_counting();

// Bytes allocated minus bytes freed since counting started
long long counted_heap_bytes();

// Stops counting
void stop_heap_counting();
