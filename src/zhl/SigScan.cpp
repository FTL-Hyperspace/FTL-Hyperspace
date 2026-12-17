#include "SigScan.h"
#include <string>
#include <cstring>
#include "hde.h"

// Pointer len in target binary
#if (defined(ZHL_TARGET_BITS) && ZHL_TARGET_BITS == 32) || (!defined(ZHL_TARGET_BITS) && UINTPTR_MAX == 0xffffffff)
	#define SIGSCAN_SLOT_SIZE 4
#else
	#define SIGSCAN_SLOT_SIZE 8
#endif

#ifdef _WIN32
    #include <windows.h>
#elif defined(__linux__)
    #include <stdio.h>
    #include <link.h>
    #include <stdlib.h>
    #include <inttypes.h>
    
    #ifdef __i386__
        #define PTR_PRINT_F "0x%08" PRIxPTR
    #elif defined(__amd64__)
        #define PTR_PRINT_F "0x%016" PRIxPTR
    #else
        #error "Unknown processor architecture not supported."
    #endif // Architecture
#elif defined(__APPLE__)
	#include <mach-o/dyld.h>
	#include <mach/vm_page_size.h>
	#include <sys/mman.h>

	#ifdef __amd64__
		#define PTR_PRINT_F "0x%016" PRIxPTR
	#else
		#error "Processor architecture not supported. Only amd64!"
	#endif // Architecture
#else
    #error "Unsupported OS"
#endif

unsigned char *SigScan::s_pBase = 0;
size_t SigScan::s_iBaseLen = 0;
unsigned char *SigScan::s_pLastStartAddress = 0;
unsigned char *SigScan::s_pLastAddress = 0;
intptr_t SigScan::s_slide = 0;
uintptr_t SigScan::s_vtableVa = 0;
int SigScan::s_iVtableSlot = 0;
bool SigScan::s_bVtableMatches = false;
bool SigScan::s_bVtableRelative = false;
#ifdef ZHL_OFFLINE_SCAN
unsigned char *SigScan::s_pImage = 0;
size_t SigScan::s_iImageLen = 0;
uintptr_t SigScan::s_imageVa = 0;
#endif
//std::list<SigScan::Match> SigScan::s_lastMatches;

//=====================================================================

SigScan::SigScan(const char *sig) : m_pAddress(0)
{
	m_bStartFromLastAddress = false;
	m_bNoReturnSeek = false;
	m_bKeepChain = false;
	m_bBackward = false;
	m_bFollowRel32 = false;
	m_bVtable = false;
	m_iVtableIndex = -1;
	m_pSlot = NULL;
	m_bAbsolute = false;
	m_absoluteVa = 0;
	m_iStartOffset = 0;
	m_bUsedAlternative = false;
	m_bNextCapture = false;
	m_alternative = nullptr;
	m_dist = 0;
	// Default signature if nothing was specified
	if(!sig || !sig[0])
	{
		if(s_lastMatches().empty())
		{
			// Look for the first function after the last scanned function
			// TODO: This sig will need a tweak for AMD64 variants
			sig = ".558bec";
		}
		else
		{
			// Get remaining matches from the last scan
			s_lastMatches().pop_front();
			m_matches = s_lastMatches();
			m_bNextCapture = true;
			m_iLength = 0;
			m_sig = NULL;
			m_mask = NULL;
			return;
		}
	}

	if(sig[0] == '@')
	{
		// Direct adress
		char *end = NULL;
		m_bAbsolute = true;
		m_absoluteVa = (uintptr_t)strtoull(sig + 1, &end, 16);
		m_iLength = 0;
		m_sig = NULL;
		m_mask = NULL;
		m_matches.push_back(Match(0, (end && *end == '+') ? (short)strtol(end + 1, NULL, 10) : 0));
		return;
	}

	int len = 0;
	for(const char *p = sig ; *p && *p != '|' ; ++p)
	{
		char c = *p;
		if(c == '#' && p[1] == '[')
		{
			for(p += 2 ; *p && *p != ']' ; ++p);
			if(!*p) break;
			continue;
		}
		len += ((c>='a' && c<='f') || (c>='A' && c<='F') || (c>='0' && c<='9') || c=='?');
	}

	m_iLength = len / 2;
	m_sig = new unsigned char[m_iLength];
	m_mask = new unsigned char[m_iLength];

	unsigned char *ps = m_sig;
	unsigned char *pm = m_mask;

	bool b = false;

	short matchStart = -1;
	int i = 0;

	for(const char *p = sig ; *p ; ++p)
	{
		int c = *p;
		if(c == '.')
		{
			m_bStartFromLastAddress = true;
			continue;
		}

		if(c == '!')
		{
			m_bNoReturnSeek = true;
			continue;
		}

		if(c == '^')
		{
			m_bBackward = true;
			continue;
		}

		if(c == '~')
		{
			m_bKeepChain = true;
			continue;
		}

		if(c == '*')
		{
			m_bFollowRel32 = true;
			continue;
		}

		if(c == '>')
		{
			m_iStartOffset = i;
			continue;
		}

		if(c == '#')
		{
			m_bVtable = true;
			if(p[1] == '[')
			{
				char *end = NULL;
				m_iVtableIndex = (int)strtol(p + 2, &end, 10);
				p = *end == ']' ? end : end - 1;
			}
			continue;
		}

		if(c == '|')
		{
			m_alternative = p + 1;  // Store pattern after |
			break;
		}

		if(c == '(')
		{
			matchStart = i;
			continue;
		}
		else if(c == ')')
		{
			m_matches.push_back(Match(matchStart, i - matchStart));

			matchStart = -1;
			continue;
		}

		if(c >= '0' && c <= '9') c -= '0';
		else if(c >= 'a' && c <= 'f') c -= ('a' - 10);
		else if(c >= 'A' && c <= 'F') c -= ('A' - 10);
		else c = -1;

		++p;

		int d = *p;
		if(!d) break;
		else if(d >= '0' && d <= '9') d -= '0';
		else if(d >= 'a' && d <= 'f') d -= ('a' - 10);
		else if(d >= 'A' && d <= 'F') d -= ('A' - 10);
		else d = -1;

		if(c >= 0 && d >= 0)
		{
			*(ps++) = (c << 4) | d;
			*(pm++) = 1;
		}
		else
		{
			*(ps++) = 0;
			*(pm++) = 0;
		}
		++i;
	}

}

//=====================================================================

SigScan::~SigScan()
{
	if(m_sig)
		delete[] m_sig;
	if(m_mask)
		delete[] m_mask;
}

bool SigScan::Scan(Callback callback)
{
	unsigned char *lastStart = s_pLastStartAddress;
	unsigned char *last = s_pLastAddress;
	std::list<Match> lastMatches = s_lastMatches();
	bool lastVtableMatches = s_bVtableMatches;

	if(m_bAbsolute)
	{
		m_pAddress = m_absoluteVa ? FromVa(m_absoluteVa) : NULL;
		if(!m_pAddress)
			return false;
		m_matches.front().address = m_pAddress;
		s_pLastStartAddress = m_pAddress;
		s_pLastAddress = m_pAddress;
		if(m_pAddress >= s_pBase && m_pAddress < s_pBase + s_iBaseLen)
			SeekReturn(m_pAddress + 1);
		s_lastMatches() = m_matches;
		s_bVtableMatches = false;
		return true;
	}

	bool found = (m_bVtable && !m_iLength) ? true : ScanPattern(callback);
	bool own = found && !m_bUsedAlternative;

	int32_t ref = 0;
	if(own && (m_bFollowRel32 || (m_bVtable && m_iLength)))
	{
		if(m_matches.empty() || m_matches.front().length != 4)
		{
			found = own = false;
		}
		else
		{
			memcpy(&ref, m_matches.front().address, 4);
		}
	}

	if(own && m_bFollowRel32 && !m_bVtable)
	{
		m_pAddress = m_matches.front().address + 4 + ref;
		s_pLastStartAddress = m_pAddress;
	}

	if(own && m_iLength)
	{
		s_bVtableMatches = m_bVtable;
	}

	if(own && m_bVtable && m_iLength)
	{
		s_bVtableRelative = m_bFollowRel32;
		found = TakeVtable(m_bFollowRel32);
		m_dist = 0;
	}
	else if(own && m_bNextCapture && s_bVtableMatches)
	{
		found = TakeVtable(s_bVtableRelative);
	}
	else if(own && m_bVtable)
	{
		if(m_iVtableIndex >= 0)
		{
			s_iVtableSlot = m_iVtableIndex;
		}
		unsigned char *slot = s_vtableVa ? FromVa(s_vtableVa + s_iVtableSlot * SIGSCAN_SLOT_SIZE) : NULL;
		uint64_t value = 0;
		if(slot)
		{
			memcpy(&value, slot, SIGSCAN_SLOT_SIZE);
		}
		m_pAddress = value ? FromVa(StoredToVa((uintptr_t)value)) : NULL;
		m_pSlot = slot;
		m_dist = s_iVtableSlot++;
		found = m_pAddress != NULL;
	}

	if(m_bKeepChain)
	{
		s_pLastStartAddress = lastStart;
		s_pLastAddress = last;
		s_lastMatches() = lastMatches;
		s_bVtableMatches = lastVtableMatches;
	}

	return found;
}

void SigScan::SeekReturn(unsigned char *fallback)
{
	T_HDE s = {0};
	int n = 0;

	do
	{
		n = HDE_DISASM(s_pLastAddress, &s);
		s_pLastAddress += n;
	} while(n && s.opcode != 0xc2 && s.opcode != 0xc3);

	if(!n)
	{
		// failed to find ret instruction for whatever reason
		s_pLastAddress = fallback;
	}
}

bool SigScan::TakeVtable(bool relative)
{
	int32_t ref = 0;
	if(m_matches.empty() || m_matches.front().length != 4) 
	{
		return false;
	}
	Match &m = m_matches.front();
	memcpy(&ref, m.address, 4);
	s_vtableVa = relative ? ToVa(m.address) + 4 + ref : StoredToVa((uint32_t)ref);
	s_iVtableSlot = 0;
	m_pAddress = m.address = FromVa(s_vtableVa);
	return m_pAddress != NULL;
}

bool SigScan::ScanPattern(Callback callback)
{
	const unsigned char *usig = m_sig;

	if(!m_iLength)
	{
		m_pAddress = s_pLastStartAddress;
		return true;
	}

	short itn = 0;

	ptrdiff_t lastPos = s_iBaseLen - m_iLength;
	ptrdiff_t off = m_iStartOffset;
	unsigned char *pOrigin = m_bStartFromLastAddress ? s_pLastAddress : s_pBase;
	ptrdiff_t pos = pOrigin - s_pBase;
	ptrdiff_t step = 1;

	if(m_bBackward)
	{
		// Walk back from the start of the last match, or from the end without '.'
		pOrigin = m_bStartFromLastAddress ? s_pLastStartAddress : s_pBase + lastPos + off + 1;
		pos = pOrigin - s_pBase - off - 1;
		if(pos > lastPos) pos = lastPos;
		step = -1;
	}

	for( ; pos >= 0 && pos <= lastPos ; pos += step)
	{
		unsigned char *pStart = s_pBase + pos;
		const unsigned char *p = pStart;
		const unsigned char *s = usig;
		const unsigned char *m = m_mask;
		size_t i;

		for(i=0 ; i<m_iLength ; ++i, ++p, ++s, ++m)
			if(*m && *s != *p) break;

		if(i == m_iLength)
		{
			m_pAddress = pStart + off;
			m_dist = m_pAddress-pOrigin;

			// Find out where the function ends
			s_pLastStartAddress = m_pAddress;

			s_pLastAddress = m_pAddress;

			if(m_bNoReturnSeek)
			{
				s_pLastAddress = pStart + m_iLength;
			}
			else
			{
				SeekReturn(pStart + m_iLength);
			}

			for(auto it = m_matches.begin() ; it != m_matches.end() ; ++it)
				it->address = pStart + it->begin;

			s_lastMatches() = m_matches;

			if(callback) callback(this);
			return true;
		}
	}

	// Try alternative pattern if first one failed
	if(m_alternative && m_alternative[0])
	{
		SigScan alt(m_alternative);
		if(alt.Scan(callback))
		{
			m_pAddress = alt.m_pAddress;
			m_dist = alt.m_dist;
			m_matches = alt.m_matches;
			m_bUsedAlternative = true;
			return true;
		}
	}

	s_pLastAddress = s_pBase;
	return false;
}

//=====================================================================
#ifdef ZHL_OFFLINE_SCAN
void SigScan::Init()
{
	// The offline scanner supplies the code section up front via InitFromBuffer.
}

void SigScan::InitFromBuffer(unsigned char *code, size_t len, uintptr_t codeVa,
	unsigned char *image, size_t imageLen, uintptr_t imageVa)
{
	s_pBase = code;
	s_iBaseLen = len;
	s_pLastStartAddress = code;
	s_pLastAddress = code;
	s_slide = (intptr_t)((uintptr_t)code - codeVa);
	s_pImage = image;
	s_iImageLen = imageLen;
	s_imageVa = imageVa;
	s_vtableVa = 0;
	s_iVtableSlot = 0;
}

unsigned char *SigScan::FromVa(uintptr_t va)
{
	uintptr_t codeVa = (uintptr_t)s_pBase - s_slide;
	if(va >= codeVa && va - codeVa < s_iBaseLen)
		return s_pBase + (va - codeVa);
	if(s_pImage && va >= s_imageVa && va - s_imageVa < s_iImageLen)
		return s_pImage + (va - s_imageVa);
	return NULL;
}

uintptr_t SigScan::StoredToVa(uintptr_t value)
{
	return value;
}
#elif defined(_WIN32)
void SigScan::Init()
{
	HMODULE hModule = GetModuleHandle(NULL);

	unsigned char *pModuleBase = (unsigned char*)hModule;
	IMAGE_DOS_HEADER *dos = (IMAGE_DOS_HEADER*)pModuleBase;

	if(dos->e_magic != IMAGE_DOS_SIGNATURE)
	{
		s_pBase = 0;
		return;
	}

	IMAGE_NT_HEADERS *pe = (IMAGE_NT_HEADERS*)(pModuleBase + dos->e_lfanew);

	if(pe->Signature != IMAGE_NT_SIGNATURE)
	{
		s_pBase = 0;
		return;
	}

	// Restrict scanning to the .text section instead of the whole image.
	// Reason: sections like .reloc can be marked discardable by the
	// Windows loader and decommitted after loading, which caused the
	// scan to hit an access violation partway through memory.
	IMAGE_SECTION_HEADER *section = IMAGE_FIRST_SECTION(pe);
	for(WORD i = 0 ; i < pe->FileHeader.NumberOfSections ; ++i, ++section)
	{
		if(memcmp(section->Name, ".text", 5) == 0)
		{
			s_pBase = pModuleBase + section->VirtualAddress;
			s_slide = (intptr_t)((uintptr_t)pModuleBase - pe->OptionalHeader.ImageBase);
			s_iBaseLen = section->Misc.VirtualSize;
			s_pLastAddress = s_pBase;
			return;
		}
	}

	// Fallback in case no .text section is found for some reason
	s_pBase = pModuleBase;
	s_slide = (intptr_t)((uintptr_t)pModuleBase - pe->OptionalHeader.ImageBase);
	s_iBaseLen = pe->OptionalHeader.SizeOfImage;
	s_pLastAddress = s_pBase;
}
#elif defined(__linux__)
size_t segmentLength = 0;
uintptr_t programBaseAddress = 0;
uintptr_t programSlide = 0;

static int callback(struct dl_phdr_info *info, size_t size, void *data) {
    static int once = 0;
    
    if(once) return 0;
    once = 1;
    
    printf("ELF Relocation addr: " PTR_PRINT_F "\n", (uintptr_t) info->dlpi_addr);
    programSlide = (uintptr_t) info->dlpi_addr;
    
    for(int j = 0; j < info->dlpi_phnum; j++) {
        ElfW(Phdr) t_phdr = info->dlpi_phdr[j];
        if(t_phdr.p_type == PT_LOAD && t_phdr.p_flags & 0x11 /* executable & read I think */) {

            printf("ELF Loaded at " PTR_PRINT_F ", " PTR_PRINT_F "\n", (uintptr_t) (info->dlpi_addr + t_phdr.p_vaddr), (uintptr_t) t_phdr.p_vaddr);

            programBaseAddress = (uintptr_t) (info->dlpi_addr + t_phdr.p_vaddr);
            
            // get segment size
            printf("SEG SIZE: 0x%016" PRIx64 "\n", t_phdr.p_memsz);
            segmentLength = t_phdr.p_memsz;

            break;
        }
    }
    
    return 0;
}

void SigScan::Init()
{
    dl_iterate_phdr(callback, NULL);

    s_pBase = (unsigned char *) programBaseAddress;
    s_slide = (intptr_t) programSlide;
    s_iBaseLen = segmentLength;
	s_pLastAddress = s_pBase;
}

#elif defined(__APPLE__)

void SigScan::Init()
{
	for (uint32_t i = 0; i < _dyld_image_count(); i++)
	{
		const struct mach_header_64* header = (const struct mach_header_64*)_dyld_get_image_header(i);
		if (!header || header->magic != MH_MAGIC_64) continue;

		if (header->filetype != MH_EXECUTE) continue; // Filter out main executable

		uintptr_t slide = _dyld_get_image_vmaddr_slide(i);
		const uint8_t* ptr = (const uint8_t*)(header + 1);

		for (uint32_t j = 0; j < header->ncmds; j++)
		{
			const struct load_command *lc = (const struct load_command *)ptr;

			if (lc->cmd == LC_SEGMENT_64)
			{
				const struct segment_command_64 *seg = (const struct segment_command_64 *)lc;

				if (strcmp(seg->segname, "__TEXT") == 0)
				{
					const struct section_64 *sect = (const struct section_64 *)(seg + 1);
					for (uint32_t k = 0; k < seg->nsects; k++)
					{
						if (strcmp(sect->sectname, "__text") == 0)
						{
							uintptr_t codeSectStart = slide + sect->addr;

							s_pBase = reinterpret_cast<unsigned char*>(codeSectStart);
							s_slide = (intptr_t)slide;
							s_iBaseLen = sect->size;
							s_pLastAddress = s_pBase;

							// pre-unprotect
							/*
							uintptr_t page_start = codeSectStart & ~(vm_page_size - 1);
							uintptr_t page_end = (codeSectStart + s_iBaseLen + vm_page_size - 1) & ~(vm_page_size - 1);
							size_t page_len = page_end - page_start;
						
							printf("[INFO] Adjusting permissions for page: 0x%lx (size: 0x%lx)\n", (unsigned long)page_start, (unsigned long)page_len);
						
							if (mprotect((void*)page_start, page_len, PROT_READ | PROT_WRITE | PROT_EXEC) != 0)
							{
								return perror("[ERROR] mprotect failed");
							}
							*/

							printf("ASLR slide amount: 0x%lx\n", slide);
							printf("__TEXT.__text start address: %lx\n", codeSectStart);
							printf("__TEXT.__text length: 0x%lx\n", s_iBaseLen);
							return;
						}
						sect++;
					}
				}
			}
			ptr += lc->cmdsize;
		}
	}
	fprintf(stderr, "[ERROR] Something went wrong while initializing the SigScanner!\n");
	return;
}

#endif

#ifndef ZHL_OFFLINE_SCAN
unsigned char *SigScan::FromVa(uintptr_t va)
{
	return (unsigned char*)(va + s_slide);
}

uintptr_t SigScan::StoredToVa(uintptr_t value)
{
	return value - s_slide;
}
#endif
