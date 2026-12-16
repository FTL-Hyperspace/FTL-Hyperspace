#pragma once

#include <string>
#include <vector>

// Reads the executable code of a binary on disk, laid out the way the OS
// loader maps it and the platform's SigScan::Init() scans it. Format is
// detected from the file. Nothing in here knows about ZHL.
// codeVa is the link-time address of the code. The image holds every loaded segment
bool ReadCodeSection(const std::string& path, std::vector<unsigned char>& code, uint64_t& codeVa,
                     std::vector<unsigned char>& image, uint64_t& imageVa, std::string& error);
