#pragma once

struct ResourceControl;

// Loads every image and atlas not loaded yet. Used by the PRELOAD_ALL console command
void force_preload_all_resources(ResourceControl* resources);
