#pragma once

#include <vector>
#include <list>
#include <stddef.h>
#include <stdint.h>

class SigScan
{
public:
	class Match
	{
	public:
		Match(short b, short n) : address(0), begin(b), length(n) {}
		~Match() {}

		unsigned char *address;
		short begin;
		short length;
	};

	typedef void (*Callback)(SigScan *scan);

private:
	static unsigned char *s_pBase;
	static size_t s_iBaseLen;
	static unsigned char *s_pLastStartAddress;
	static unsigned char *s_pLastAddress;
	static intptr_t s_slide;
	static uintptr_t s_vtableVa;
	static int s_iVtableSlot;
	static bool s_bVtableMatches;
	static bool s_bVtableRelative;
#ifdef ZHL_OFFLINE_SCAN
	static unsigned char *s_pImage;
	static size_t s_iImageLen;
	static uintptr_t s_imageVa;
#endif
	static std::list<Match>& s_lastMatches() {
        static std::list<Match> s_lastMatches;
        return s_lastMatches;
	}

private:
	size_t m_iLength;
	unsigned char *m_sig;
	unsigned char *m_mask;
	std::list<Match> m_matches;

	bool m_bNoReturnSeek;
	bool m_bStartFromLastAddress;
	bool m_bBackward;
	bool m_bKeepChain;
	bool m_bFollowRel32;
	bool m_bVtable;
	int m_iVtableIndex;
	bool m_bAbsolute;
	uintptr_t m_absoluteVa;
	size_t m_iStartOffset;
	bool m_bUsedAlternative;
	bool m_bNextCapture;
	const char *m_alternative;  // For OR patterns: "pattern1|pattern2"

	unsigned char *m_pAddress;
	unsigned char *m_pSlot;  // '#': where the slot is
	int m_dist;

public:
	SigScan(const char *sig);
	~SigScan();

	bool Scan(Callback callback = NULL);

private:
	bool ScanPattern(Callback callback);
	static void SeekReturn(unsigned char *fallback);
	static unsigned char *FromVa(uintptr_t va);
	static uintptr_t ToVa(const unsigned char *p) {return (uintptr_t)p - s_slide;}
	static uintptr_t StoredToVa(uintptr_t value);
	bool TakeVtable(bool relative);

public:

	void *GetAddress() const {return m_pAddress;}
	template <class T> T GetAddress() const
	{
		return reinterpret_cast<T>(m_pAddress);
	}
	int GetDistance() const {return m_dist;}
	void *GetSlot() const {return m_pSlot;}

	int GetMatchCount() const {return m_matches.size();}
	const Match &GetMatch(int i = 0) const
	{
		auto it = m_matches.cbegin();
		for( ; i && it != m_matches.cend() ; ++it, --i);
		return *it;
	}

public:
	static void *GetBaseAddress() {return (void*)s_pBase;}
	static size_t GetBaseLength() {return s_iBaseLen;}
	static void Init();
#ifdef ZHL_OFFLINE_SCAN
	static void InitFromBuffer(unsigned char *code, size_t len, uintptr_t codeVa, unsigned char *image, size_t imageLen, uintptr_t imageVa);  // code section read from disk
#endif
};
