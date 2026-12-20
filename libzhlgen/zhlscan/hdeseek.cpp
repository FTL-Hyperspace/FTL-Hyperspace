// Used by libzhlgen/zhl_chain_opt.py. Mirrors SigScan::Scan's function-end seek: decode from start until a c2/c3 opcode
// or a zero-length decode; returns the offset after it, or -1 when decoding failed.
#include <cstdint>
#include <cstddef>
#ifdef HDE32
#include "hde32/include/hde32.h"
#define T hde32s
#define DIS hde32_disasm
#else
#include "hde64/include/hde64.h"
#define T hde64s
#define DIS hde64_disasm
#endif
extern "C" long long seek_ret(const unsigned char *base, size_t start) {
    const unsigned char *p = base + start;
    T s = {0};
    unsigned n;
    do { n = DIS(p, &s); p += n; } while (n && s.opcode != 0xc2 && s.opcode != 0xc3);
    if (!n) return -1;
    return (long long)(p - base);
}
// Instruction length and selected fields, for wildcarding relocatable operands.
extern "C" int insn_info(const unsigned char *p, int *out) {
    T s = {0};
    unsigned n = DIS(p, &s);
    out[0] = s.opcode; out[1] = s.opcode2; out[2] = s.modrm; out[3] = (int)s.flags;
    out[4] = s.len;
    return (int)n;
}
