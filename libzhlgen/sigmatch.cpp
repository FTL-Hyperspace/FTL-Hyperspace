// Byte pattern search for zhl_chain_opt.py written in C for better speed (loaded via ctypes).
// mask[i] == 0 makes pat[i] a wildcard.
// Anchor is the index of one fixed byte in the pattern, ideally a rare one.
// The search will then only look for that byte with memchr and only compares the whole pattern then.
// -1 would mean the pattern is fully wildcarded wildcarded.
#include <cstdint>
#include <cstring>

typedef long long i64;

static inline bool matches(const uint8_t *s, const uint8_t *pattern, const uint8_t *mask, i64 length)
{
	for(i64 i = 0 ; i < length ; ++i)
	{
		if(mask[i] && s[i] != pattern[i])
		{
			return false;
		}
	}
	return true;
}

extern "C" {

// Lowest start in [from, last] (and start + length <= codeSize), or -1
i64 sm_find(const uint8_t *code, i64 codeSize, const uint8_t *pattern, const uint8_t *mask, i64 length, i64 anchor, i64 from, i64 last)
{
	if(last > codeSize - length) last = codeSize - length;
	if(from < 0) from = 0;
	if(from > last) return -1;
	if(anchor < 0) return from;
	const uint8_t a = pattern[anchor];
	const uint8_t *p = code + from + anchor;
	const uint8_t *end = code + last + anchor + 1;
	while(p < end)
	{
		p = (const uint8_t *)memchr(p, a, end - p);
		if(!p) return -1;
		const uint8_t *s = p - anchor;
		if(matches(s, pattern, mask, length)) return s - code;
		++p;
	}
	return -1;
}

// Last match starting in [low, high], or -1
i64 sm_rfind(const uint8_t *code, i64 codeSize, const uint8_t *pattern, const uint8_t *mask, i64 length, i64 anchor, i64 high, i64 low)
{
	if(high > codeSize - length) high = codeSize - length;
	if(low < 0) low = 0;
	if(high < low) return -1;
	if(anchor < 0) return high;
	const uint8_t a = pattern[anchor];
	for(i64 s = high ; s >= low ; --s)
	{
		if(code[s + anchor] == a && matches(code + s, pattern, mask, length))
		{
			return s;
		}
	}
	return -1;
}

// Number of matches starting at from or later, at most limit
i64 sm_count(const uint8_t *code, i64 codeSize, const uint8_t *pattern, const uint8_t *mask, i64 length, i64 anchor, i64 from, i64 limit)
{
	i64 count = 0;
	while(count < limit)
	{
		i64 p = sm_find(code, codeSize, pattern, mask, length, anchor, from, codeSize - length);
		if(p < 0) break;
		++count;
		from = p + 1;
	}
	return count;
}

}
