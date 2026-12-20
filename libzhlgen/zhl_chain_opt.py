#!/usr/bin/env python3
"""Offline ZHL signature checker and chain optimizer for ELF (Linux) and PE (Windows) binaries.

Emulates SigScan exactly (same scan region, same '.', '!', '|', '^', '~', '*',
'>', '@' and ret-seek semantics via the real HDE decoder) over every definition of a platform in the
order the generated FTLGame*.cpp registers them, on several binaries at once.
Unlike zhlscan it keeps going after a failure, and it knows from the binaries'
symbols where every function really is, so it can:

  * report every definition that fails or binds to the wrong address,
  * propose (and with --write apply) the shortest signature that lands on the
    right function in every binary: chained with '.' from the previous match
    whenever the target lies after it, absolute otherwise.

    zhl_chain_opt.py --platform ELF64 BIN [BIN ...] [--write] [--shorten] [--chain-first]

The binaries must carry symbols (the Linux and Windows builds do); list the
oldest first, the last one is the build the .zhl address comments refer to.
What it changes, in order of preference:

  * a wrong match whose target lies behind the previous match: shortest '.' chain
  * the previous function ends in a tail call (no ret, so the ret-seek runs past
    the target): '!' on the previous signature, then a short chain
  * no chain exists (sibling functions identical up to relocations, or the
    builds differ in layout): noHook anchors at 16-byte aligned addresses
    (function starts first), up to two deep, then a short chain
  * otherwise an absolute signature that is unique in every binary
  * a correct but unchained signature that is not the first of its file: '.' chain
    if that is not longer
  * a long signature, one with alternatives or behind noHook anchors: a clearly
    shorter '^' one (only what lies behind the target has to differ, '.^' walks
    back from the last match) or a '~*' one on a call to the target, if the next
    signature still finds the same; --no-follow turns this off. With --trust-current
    the functions found now are taken as right (after verify_sigs.py passed)

Variables are not rewritten; their resolved data symbols are listed and flagged
when the name does not fit. Run verify_sigs.py afterwards for the authoritative
check with the game's own SigScan.
"""

import argparse
import bisect
import ctypes
import fnmatch
import os
import re
import struct
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BUILD_DIR = Path(os.environ.get('ZHLSCAN_BUILD_DIR', ROOT / 'build-zhlscan'))
sys.path.insert(0, str(HERE))
import compare_zhl_nm as cmp  # noqa: E402  (INTENTIONAL_MISMATCHES and helpers)
from preprocess import defines_for, preprocess  # noqa: E402

PLATFORMS = {
    # generated name, zhl folder, bits, stripped header, target triple (as in parsefuncs.sh)
    'ELF64': ('FTLGameELF64.cpp', 'ELF_amd64/1.6.13', 64, 'ELF_amd64/FTLGameStripped.h', 'x86_64-pc-linux'),
    'ELF32': ('FTLGameELF32.cpp', 'ELF_x86/1.6.13', 32, 'ELF_x86/FTLGameStripped.ELF32.h', 'i386-pc-linux'),
    # win32/1.6.9 is the old single-version set the build still uses; the multi-version set
    # (1.6.9 to 1.6.13) lives in win32/1.6.13.
    'WIN32': ('FTLGameWin32.cpp', os.environ.get('ZHL_WIN32_DIR', 'win32/1.6.13'), 32,
              'win32/FTLGameStripped.h', 'i386-w64-mingw32'),
}
# The tool generates its own copy of the code, so a zhl folder the build does not use
# (win32/1.6.13) can be checked without touching generated/.
GEN_DIR = Path(os.environ.get('TMPDIR', '/tmp')) / 'zhl_chain_opt_generated'
MAXLEN = 128
SIG_BUFFER = 512   # char _sig[512] in zhl_internal.h, filled by strcpy: text + NUL must fit
MAX_SIG_CHARS = 250  # project rule: a whole signature string, all '|' alternatives together
LONG_ABSOLUTE = (MAX_SIG_CHARS - 2) // 2

# HDE flags
F_MODRM, F_IMM8, F_IMM16, F_IMM32, F_IMM64 = 0x1, 0x4, 0x8, 0x10, 0x20
F_DISP8, F_DISP16, F_DISP32, F_RELATIVE, F_ERROR = 0x40, 0x80, 0x100, 0x200, 0x1000


# --------------------------------------------------------------------------- binaries

# --------------------------------------------------------------------------- pattern search

def _load_sigmatch():
    """sigmatch.cpp as a shared library, built on demand (None: the re fallback is used)."""
    src = HERE / 'sigmatch.cpp'
    out = HERE.parent / 'build-sigmatch' / ('libsigmatch' + ('.dylib' if sys.platform == 'darwin' else '.so'))
    try:
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            out.parent.mkdir(exist_ok=True)
            subprocess.run([os.environ.get('CXX', 'c++'), '-O2', '-shared', '-fPIC', '-o', str(out), str(src)], check=True)
        lib = ctypes.CDLL(str(out))
    except (OSError, subprocess.CalledProcessError) as e:
        print(f'sigmatch: {e}, using the slower re fallback', file=sys.stderr)
        return None
    i64, ptr = ctypes.c_longlong, ctypes.c_char_p
    for f in (lib.sm_find, lib.sm_rfind, lib.sm_count):
        f.restype = i64
        f.argtypes = [ptr, i64, ptr, ptr, i64, i64, i64, i64]
    return lib


SIGMATCH = None if os.environ.get('ZHL_NO_SIGMATCH') else _load_sigmatch()
# Byte values that are common in x86 code: a fixed byte outside them makes a better memchr anchor
COMMON_BYTES = set(b'\x00\xff\x8b\x89\x24\x45\xe8\x83\x4c\x44\x04\x08\xcc\x90\x85\x0f\x75\x74\xc7\x5d\x55\xc3\x8d\x01\x10\x0c\x50\x8b\x48')


class _Match:
    __slots__ = ('_start',)

    def __init__(self, start):
        self._start = start

    def start(self):
        return self._start


class Rx:
    """A masked byte pattern (int or None per byte) with the parts of the re API used here."""
    __slots__ = ('pat', 'mask', 'L', 'anchor', '_re')

    def __init__(self, pattern):
        self.L = len(pattern)
        self.pat = bytes(0 if x is None else x for x in pattern)
        self.mask = bytes(0 if x is None else 1 for x in pattern)
        fixed = [i for i, x in enumerate(pattern) if x is not None]
        rare = [i for i in fixed if pattern[i] not in COMMON_BYTES]
        self.anchor = (rare or fixed or [-1])[0]
        self._re = None

    def regex(self):
        if self._re is None:
            self._re = re.compile(b''.join(b'.' if not m else re.escape(bytes([x])) for x, m in zip(self.pat, self.mask)), re.DOTALL)
        return self._re

    def search(self, code, pos=0, endpos=None):
        """First match lying wholly in code[pos:endpos], like re's search."""
        endpos = len(code) if endpos is None else min(endpos, len(code))
        if SIGMATCH is None:
            m = self.regex().search(code, pos, endpos)
            return _Match(m.start()) if m else None
        p = SIGMATCH.sm_find(code, len(code), self.pat, self.mask, self.L, self.anchor, pos, endpos - self.L)
        return _Match(p) if p >= 0 else None

    def rfind(self, code, hi, lo=0):
        """Highest match start in [lo, hi], or None (the match may extend past hi)."""
        if SIGMATCH is None:
            look = re.compile(b'(?=' + self.regex().pattern + b')', re.DOTALL)
            win, top = 4096, hi
            while top >= lo:
                bottom = max(lo, top - win)
                found = None
                for m in look.finditer(code, bottom, len(code)):
                    if m.start() > top:
                        break
                    found = m.start()
                if found is not None:
                    return found
                top = bottom - 1
                win *= 4
            return None
        p = SIGMATCH.sm_rfind(code, len(code), self.pat, self.mask, self.L, self.anchor, hi, lo)
        return p if p >= 0 else None

    def count(self, code, limit=2):
        """Matches (overlapping ones too), at most limit."""
        if SIGMATCH is None:
            n, m = 0, self.search(code)
            while m and n < limit:
                n += 1
                m = self.search(code, m.start() + 1)
            return n
        return SIGMATCH.sm_count(code, len(code), self.pat, self.mask, self.L, self.anchor, 0, limit)


def clone_key(mangled):
    """A symbol name that is the same in every build: GCC numbers its clones per build."""
    return re.sub(r'\.(part|constprop|isra|cold|lto_priv)\.\d+', r'.\1', mangled.lstrip('_'))


def hde_library(bits):
    """Builds (once) the HDE length decoder SigScan uses, as a library for ctypes."""
    lib = BUILD_DIR / f'libzhlhde{bits}.so'
    src = HERE / 'zhlscan' / 'hdeseek.cpp'
    hde = ROOT / 'third_party' / 'detours'
    if not lib.is_file() or lib.stat().st_mtime < src.stat().st_mtime:
        BUILD_DIR.mkdir(parents=True, exist_ok=True)
        impl = hde / f'hde{bits}' / 'src' / f'hde{bits}.cpp'
        defs = ['-DHDE32'] if bits == 32 else []
        subprocess.run([os.environ.get('CXX', 'c++'), '-O2', '-shared', '-fPIC', '-std=c++17', *defs, f'-I{hde}', '-o', str(lib), str(src), str(impl)], check=True)
    return lib


class Binary:
    def __init__(self, path, bits):
        self.path = Path(path)
        self.name = self.path.name
        if self.name.lower() == 'ftlgame.exe':
            self.name = f'{self.path.parent.parent.name}/{self.path.parent.name}'
        self.bits = bits
        data = self.path.read_bytes()
        self.relocs = None
        m = re.search(rb'GCC: \(GNU\) [0-9.]+', data)
        self.compiler = m.group(0).decode() if m else 'unknown'
        if data[:2] == b'MZ':
            self._load_pe(data)
        else:
            self._load_elf(data)
        self.hde = ctypes.CDLL(str(hde_library(bits)))
        self.hde.seek_ret.restype = ctypes.c_longlong
        self.hde.seek_ret.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        self.hde.insn_info.restype = ctypes.c_int
        self.hde.insn_info.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        # Padding so the decoder can never run off the end of the buffer: a ret seek that
        # reaches the end of the code (a '^' match near it) stops there.
        self._cbuf = ctypes.create_string_buffer(bytes(self.code) + b'\xc3' * 64, len(self.code) + 64)
        self._load_symbols()
        self._ret_cache = {}

    def _load_pe(self, data):
        """Mirrors the Windows SigScan::Init: .text for its full VirtualSize."""
        pe, = struct.unpack_from('<I', data, 0x3c)
        nsec, = struct.unpack_from('<H', data, pe + 6)
        optsz, = struct.unpack_from('<H', data, pe + 20)
        opt = pe + 24
        magic, = struct.unpack_from('<H', data, opt)
        image_base, = struct.unpack_from('<I', data, opt + 28) if magic == 0x10b else struct.unpack_from('<Q', data, opt + 24)
        size_image, = struct.unpack_from('<I', data, opt + 56)
        ddir = opt + (96 if magic == 0x10b else 112)
        reloc_rva, reloc_size = struct.unpack_from('<II', data, ddir + 5 * 8)
        sections = []
        for i in range(nsec):
            o = opt + optsz + 40 * i
            name = data[o:o + 8].rstrip(b'\0').decode('latin1')
            vsize, va, rsize, roff = struct.unpack_from('<IIII', data, o + 8)
            sections.append((name, va, vsize, rsize, roff))
        self._image = (data, image_base, sections)
        text = next(sec for sec in sections if sec[0] == '.text')
        _, va, vsize, rsize, roff = text
        self.vaddr = image_base + va
        self.code = data[roff:roff + min(vsize, rsize)] + b'\0' * max(0, vsize - rsize)
        self.image_lo, self.image_hi = image_base, image_base + size_image
        self.loads = [(image_base, image_base + size_image)]

        def rva_to_off(rva):
            for _, sva, svs, srs, sro in sections:
                if sva <= rva < sva + max(svs, srs):
                    return sro + rva - sva
            return None
        # Base relocations: every absolute address the loader patches, as offsets into .text.
        self.relocs = set()
        o = rva_to_off(reloc_rva) if reloc_rva else None
        end = o + reloc_size if o is not None else 0
        while o is not None and o + 8 <= end:
            page, block = struct.unpack_from('<II', data, o)
            if block < 8:
                break
            for k in range((block - 8) // 2):
                e, = struct.unpack_from('<H', data, o + 8 + 2 * k)
                if e >> 12 in (3, 10):
                    rva = page + (e & 0xfff)
                    if va <= rva < va + vsize:
                        self.relocs.add(rva - va)
            o += block

    def _load_elf(self, data):
        assert data[:4] == b'\x7fELF'
        is64 = data[4] == 2
        if is64:
            phoff, = struct.unpack_from('<Q', data, 0x20)
            phentsize, phnum = struct.unpack_from('<HH', data, 0x36)
        else:
            phoff, = struct.unpack_from('<I', data, 0x1c)
            phentsize, phnum = struct.unpack_from('<HH', data, 0x2a)
        self.loads = []
        seg = None
        for i in range(phnum):
            o = phoff + i * phentsize
            if is64:
                p_type, p_flags, p_offset, p_vaddr, _, p_filesz, p_memsz, _ = struct.unpack_from('<IIQQQQQQ', data, o)
            else:
                p_type, p_offset, p_vaddr, _, p_filesz, p_memsz, p_flags, _ = struct.unpack_from('<IIIIIIII', data, o)
            if p_type == 1:
                self.loads.append((p_vaddr, p_vaddr + p_memsz))
                if seg is None and p_flags & 1:
                    seg = (p_offset, p_vaddr, p_filesz, p_memsz)
        off, vaddr, filesz, memsz = seg
        self.vaddr = vaddr
        self.code = data[off:off + filesz] + b'\0' * (memsz - filesz)
        self.image_lo = min(a for a, _ in self.loads)
        self.image_hi = max(b for _, b in self.loads)

    def _load_symbols(self):
        raw = subprocess.run(['nm', str(self.path)], capture_output=True, text=True).stdout.splitlines()
        dem = subprocess.run(['nm', '-C', str(self.path)], capture_output=True, text=True).stdout.splitlines()
        assert len(raw) == len(dem)
        self.addr_syms = defaultdict(list)       # seg offset -> [(mangled, demangled)]
        self.short = defaultdict(set)            # demangled short name -> {seg offset}
        self.mangled = {}                        # mangled -> seg offset
        self.keyed = defaultdict(set)            # mangled without clone numbers -> {seg offset}
        for r, d in zip(raw, dem):
            m = re.match(r'([0-9a-fA-F]+)\s+([tTwW])\s+(.+)', r)
            md = re.match(r'([0-9a-fA-F]+)\s+([tTwW])\s+(.+)', d)
            if not m or not md:
                continue
            off = int(m.group(1), 16) - self.vaddr
            if not 0 <= off < len(self.code):
                continue
            mang, full = m.group(3), md.group(3)
            self.addr_syms[off].append((mang, full))
            self.mangled.setdefault(mang, off)
            self.keyed[clone_key(mang)].add(off)
            short = full.split('(')[0] if '(' in full else full
            short = re.sub(r'\[abi:[^\]]*\]', '', short)
            self.short[short].add(off)
            n = cmp.normalize_nm_template_callable(short)
            if n != short:
                self.short[n].add(off)
        self.sym_addrs = sorted(self.addr_syms)
        self.data_syms = {}
        for d in dem:
            m = re.match(r'([0-9a-fA-F]+)\s+([bBdDrRvV])\s+(.+)', d)
            if m:
                self.data_syms.setdefault(int(m.group(1), 16), m.group(3))
        self.data_addrs = sorted(self.data_syms)
        self.data_by_name = {}
        for a, n in self.data_syms.items():
            self.data_by_name.setdefault(n, a)
        self._ref_sites = None

    def read_u32(self, va):
        """A 32-bit value of the PE image at va, or None."""
        img = getattr(self, '_image', None)
        if img is None:
            return None
        data, base, sections = img
        for _, sva, svs, srs, sro in sections:
            o = va - base - sva
            if 0 <= o and o + 4 <= srs:
                return struct.unpack_from('<I', data, sro + o)[0]
        return None

    def vtables(self):
        """class -> (address of slot 0, [code offset per slot]) for every 'vtable for' symbol."""
        if getattr(self, '_vtables', None) is None:
            self._vtables = {}
            for name, a in self.data_by_name.items():
                if not name.startswith('vtable for '):
                    continue
                vptr = a + 8   # offset to top and typeinfo come first
                slots = []
                while True:
                    v = self.read_u32(vptr + 4 * len(slots))
                    if v is None or v - self.vaddr not in self.addr_syms:
                        break
                    slots.append(v - self.vaddr)
                if slots:
                    self._vtables[name[len('vtable for '):]] = (vptr, slots)
        return self._vtables

    def find_vtables(self, ref, translate):
        """Vtables of a binary without symbols: ref's vtables, located by the functions whose
        offsets translate (ref offset -> own offset) knows."""
        img = getattr(self, '_image', None)
        if img is None:
            return
        data, base, sections = img
        where = defaultdict(list)
        for name, sva, svs, srs, sro in sections:
            if name == '.text':
                continue
            for o in range(0, srs - 3, 4):
                where[struct.unpack_from('<I', data, sro + o)[0]].append(base + sva + o)
        self._vtables = {}
        # Every known slot votes for the vtables that hold it; a wrong translation (e.g. of a broken
        # vtable declaration) only loses votes. Siblings share most inherited slots: a vtable taken
        # by one class drops out for the others, until nothing changes.
        votes = {}
        for cls, (_, slots) in ref.vtables().items():
            known = [(k, translate[o]) for k, o in enumerate(slots) if o in translate]
            v = defaultdict(int)
            for k, o in known:
                for loc in where.get(self.vaddr + o, ()):
                    v[loc - 4 * k] += 1
            if v:
                votes[cls] = (len(known), v)
        taken = set()
        progress = True
        while progress:
            progress = False
            for cls, (n, v) in votes.items():
                if cls in self._vtables:
                    continue
                best = sorted(((c, loc) for loc, c in v.items() if loc not in taken), reverse=True)
                if best and best[0][0] * 2 > n and (len(best) == 1 or best[1][0] < best[0][0]):
                    vp = best[0][1]
                    nslots = len(ref.vtables()[cls][1])
                    self._vtables[cls] = (vp, [(self.read_u32(vp + 4 * k) or 0) - self.vaddr for k in range(nslots)])
                    taken.add(vp)
                    progress = True

    def data_refs(self, va):
        """Offsets in .text of relocated 32-bit operands that hold va."""
        if self._ref_sites is None:
            self._ref_sites = defaultdict(list)
            for p in sorted(getattr(self, 'relocs', ()) or ()):
                if p + 4 <= len(self.code):
                    self._ref_sites[struct.unpack_from('<I', self.code, p)[0]].append(p)
        return self._ref_sites.get(va, [])

    def func_of(self, off):
        i = bisect.bisect_right(self.sym_addrs, off) - 1
        return self.sym_addrs[i] if i >= 0 else None

    def short_of(self, off):
        """All functions sharing a plain name with the one at off (its clone family)."""
        out = set()
        for _, full in self.addr_syms.get(off, ()):
            out |= self.short.get(cmp.CLONE_SUFFIX_RE.sub('', full).split('(')[0], set())
        return out

    def describe_data(self, vaddr):
        i = bisect.bisect_right(self.data_addrs, vaddr) - 1
        if i < 0:
            return f'0x{vaddr:x}'
        a = self.data_addrs[i]
        return f'0x{vaddr:x} = {self.data_syms[a]}' + (f' +0x{vaddr - a:x}' if vaddr != a else '')

    def describe(self, off):
        if off is None:
            return 'NOT FOUND'
        i = bisect.bisect_right(self.sym_addrs, off) - 1
        if i < 0:
            return f'0x{off + self.vaddr:x}'
        a = self.sym_addrs[i]
        name = self.addr_syms[a][0][1][:70]
        return f'0x{off + self.vaddr:x} = {name}' + (f' +0x{off - a:x}' if off != a else '')

    def seek_ret(self, start):
        r = self._ret_cache.get(start)
        if r is None:
            r = self.hde.seek_ret(self._cbuf, start)
            self._ret_cache[start] = r
        return r

    def insn(self, off):
        out = (ctypes.c_int * 5)()
        n = self.hde.insn_info(ctypes.addressof(self._cbuf) + off, out)
        info = list(out)
        if self.bits == 32:
            # HDE32 has no F_IMM64, so its DISP8/DISP16/DISP32/RELATIVE sit one bit lower
            # than HDE64's, whose values the F_* constants here use.
            f = info[3]
            info[3] = (f & 0x1f) | ((f & 0x1e0) << 1) | (f & ~0x3ff)
        return n, info


# --------------------------------------------------------------------------- signatures

@dataclass
class Sig:
    text: str
    chain: bool = False
    noret: bool = False
    pattern: list = field(default_factory=list)   # int or None per byte
    alternative: str = None
    backward: bool = False     # '^'
    keep: bool = False         # '~'
    follow: bool = False       # '*'
    start: int = 0             # '>': offset of the function start in the pattern
    caps: list = field(default_factory=list)      # (begin, length) per capture
    absolute: int = None       # '@address'
    vtable: bool = False       # '#': a vtable reference, or its next slot without a pattern
    vt_index: int = None       # '#[N]'

    @classmethod
    def parse(cls, text):
        s = cls(text)
        body = text.replace('\\?', '?')
        if '|' in body:
            body, s.alternative = body.split('|', 1)
        if '#' in body:
            s.vtable = True
            m = re.search(r'#\[(\d+)\]', body)
            if m:
                s.vt_index = int(m.group(1))
                body = body.replace(m.group(0), '')
        if body.startswith('@'):
            m = re.match(r'@([0-9a-fA-F]+)', body)
            s.absolute = int(m.group(1), 16) if m else 0
            return s
        s.chain = '.' in body
        s.noret = '!' in body
        s.backward = '^' in body
        s.keep = '~' in body
        s.follow = '*' in body
        i, k, cap = 0, 0, None
        while k < len(body):
            c = body[k]
            if c == '>':
                s.start = i
            elif c == '(':
                cap = i
            elif c == ')' and cap is not None:
                s.caps.append((cap, i - cap))
                cap = None
            elif c in '0123456789abcdefABCDEF?' and k + 1 < len(body):
                pair = body[k:k + 2]
                s.pattern.append(None if '?' in pair else int(pair, 16))
                i += 1
                k += 2
                continue
            k += 1
        return s

    def regex(self):
        return Rx(self.pattern)


def last_match(b, rx, hi, lo=0):
    """Highest match start in [lo, hi] (the backward '^' scan), or None."""
    return rx.rfind(b.code, hi, lo)


class ScanState:
    def __init__(self, binary):
        self.b = binary
        self.last = 0
        self.last_start = 0
        self.moved = 0   # positions the scanner compared, the measure of scan time
        self.vt = None   # the last '#' vtable (address of slot 0) and its next slot
        self.slot = 0
        self.trace = None  # a list to get (sig, ('fwd', start) or ('back', highest start), match) per pattern search


def variable_value(b, d, pos):
    """What VariableDefinition::Load stores, as a description, for an offsetVariable/variable."""
    sig = Sig.parse(d.sig.split('|')[0])
    body = d.sig.replace('\\?', '?').split('|')[0]
    clean = re.sub(r'[^0-9a-fA-F?()]', '', body)
    i = 0
    cap = None
    k = 0
    while k < len(clean):
        if clean[k] == '(':
            cap = [i, None]
            k += 1
            continue
        if clean[k] == ')':
            cap[1] = i - cap[0]
            break
        i += 1
        k += 2
    if cap is None or cap[1] is None:
        return None
    off, ln = pos + cap[0], cap[1]
    raw = int.from_bytes(b.code[off:off + ln], 'little', signed=(ln == 4))
    if d.decl.lstrip().startswith('offsetVariable'):
        return b.describe_data(b.vaddr + off + ln + raw)
    if d.kind == 'noop':
        return 'noop at ' + b.describe(off)
    return b.describe_data(raw & ((1 << (8 * ln)) - 1)) if ln >= 4 else f'value {raw}'


def var_name_ok(name, desc):
    if desc is None or desc.startswith('noop at'):
        if desc and name.startswith('Global__NOP__'):
            return cmp.nop_target(name) in desc
        return True
    sym = desc.split(' = ', 1)[-1]
    sym = re.sub(r'\s*\+0x[0-9a-f]+$', '', sym)
    sym = re.sub(r'^vtable for ', '', sym)
    last = re.split(r'::|\s', re.sub(r'\(.*?\)', '', sym))[-1].lower()
    return last in name.lower()


def scan(state, sig_text, _regex_cache={}):
    """One SigScan::Scan(); returns the match offset or None and updates state."""
    s = _regex_cache.get(('sig', sig_text))
    if s is None:
        s = _regex_cache[('sig', sig_text)] = Sig.parse(sig_text)
    b = state.b
    if s.absolute is not None:
        off = s.absolute - b.vaddr if s.absolute else -1
        if not 0 <= off < len(b.code):
            state.last = 0
            return None
        state.last_start = off
        r = b.seek_ret(off + 1)
        state.last = r if r >= 0 else off + 1
        return off
    if s.vtable and not s.pattern:
        if s.vt_index is not None:
            state.slot = s.vt_index
        v = b.read_u32(state.vt + 4 * state.slot) if state.vt is not None else None
        state.slot += 1
        return v - b.vaddr if v and 0 <= v - b.vaddr < len(b.code) else None
    if not s.pattern:
        return state.last_start
    rx = _regex_cache.get(sig_text)
    if rx is None:
        rx = _regex_cache[sig_text] = s.regex()
    saved = (state.last, state.last_start)
    L, off = len(s.pattern), s.start
    last_pos = len(b.code) - L
    if s.backward:
        origin = state.last_start if s.chain else last_pos + off + 1
        hi = min(origin - off - 1, last_pos)
        p = last_match(b, rx, hi) if hi >= 0 else None
        state.moved += max(0, hi - (p if p is not None else -1))
        window = ('back', hi)
    else:
        frm = state.last if s.chain else 0
        m = rx.search(b.code, frm)
        p = m.start() if m else None
        state.moved += max(0, (p + 1 if p is not None else last_pos + 1) - frm)
        window = ('fwd', frm)
    if state.trace is not None:
        state.trace.append((s, window, p))
    if p is not None:
        pos = p + off
        state.last_start = pos
        if s.noret:
            state.last = p + L
        else:
            r = b.seek_ret(pos)
            state.last = r if r >= 0 else p + L
        if s.vtable:
            if not s.caps or s.caps[0][1] != 4:
                pos = None
            else:
                state.vt = struct.unpack_from('<I', b.code, p + s.caps[0][0])[0]
                state.slot = 0
                pos = state.vt - b.vaddr   # the hit of a vtable declaration is the vtable
        elif s.follow:
            # The pattern matched, so the chain moved even when the target is unusable
            if not s.caps or s.caps[0][1] != 4:
                pos = None
            else:
                c = p + s.caps[0][0]
                pos = state.last_start = c + 4 + struct.unpack_from('<i', b.code, c)[0]
                if not 0 <= pos < len(b.code):
                    pos = None
    elif s.alternative:
        pos = scan(state, s.alternative)
    else:
        pos = None
        state.last = 0
    if s.keep:
        state.last, state.last_start = saved
    return pos


# --------------------------------------------------------------------------- definitions

@dataclass
class Definition:
    kind: str            # func / var / noop
    name: str
    sig: str
    typeexpr: str = ''
    file: Path = None
    line: int = None     # index of the signature line in the file
    decl: str = ''
    nohook: bool = False
    first_in_file: bool = False
    decl_line: int = None


CPP_FUNC = re.compile(r'static FunctionDefinition funcObj\("([^"]+)", typeid\((.*)\), "((?:[^"\\]|\\.)*)", ')
CPP_VAR = re.compile(r'static VariableDefinition \w+\("([^"]+)", "((?:[^"\\]|\\.)*)", ')
CPP_NOOP = re.compile(r'static NoOpDefinition \w+\("([^"]+)", "((?:[^"\\]|\\.)*)"')
CPP_OVERRIDE = re.compile(r'static OverrideDefinition \w+\("([^"]+)", typeid\((.*)\), "((?:[^"\\]|\\.)*)"')
ZHL_SIG = re.compile(r'^(\s*)"((?:[^"\\]|\\.)*)"\s*:(.*)$')


def read_definitions(text):
    """The definitions of a preprocessed generated file, in the order SigScan loads them."""
    defs = []
    for line in text.splitlines():
        m = CPP_FUNC.search(line)
        if m:
            # A declared function has no signature, Hyperspace implements it
            if m.group(3):
                defs.append(Definition('func', m.group(1), m.group(3), m.group(2)))
            continue
        m = CPP_OVERRIDE.search(line)
        if m:
            # Takes its vtable slot like a function without signature
            defs.append(Definition('override', m.group(1), m.group(3), m.group(2)))
            continue
        m = CPP_VAR.search(line)
        if m:
            defs.append(Definition('var', m.group(1), m.group(2)))
            continue
        m = CPP_NOOP.search(line)
        if m:
            defs.append(Definition('noop', m.group(1), m.group(2)))
    return defs


def load_definitions(platform):
    cpp_name, zhl_dir, bits = PLATFORMS[platform][:3]
    text = (GEN_DIR / platform / cpp_name).read_text()
    defs = read_definitions(preprocess(text, defines_for(cpp_name, '1.6.9' if zhl_dir.endswith('1.6.9') else '1.6.13')))

    # Map every definition back to its .zhl line. Files are processed in the
    # generator's order (sorted by path); within a file match on (sig, name).
    files = sorted((ROOT / 'libzhlgen' / 'test' / 'functions' / zhl_dir).glob('*.zhl'), key=lambda p: str(p))
    entries = []
    for f in files:
        lines = f.read_text().splitlines()
        for i, l in enumerate(lines):
            m = ZHL_SIG.match(l)
            if not m:
                continue
            decl, decl_line = '', None
            for j in range(i + 1, min(i + 6, len(lines))):
                if lines[j].strip() and not lines[j].strip().startswith('//'):
                    decl, decl_line = lines[j], j
                    break
            entries.append([f, i, m.group(2), decl, False, decl_line])
    by_file = defaultdict(list)
    for e in entries:
        by_file[e[0]].append(e)
    file_index = {f: i for i, f in enumerate(files)}
    # parsefuncs.lua writes every '?' as '\\?' (trigraphs), the .zhl may or may not: compare unescaped
    unesc = lambda t: t.replace('\\?', '?')
    by_sig = defaultdict(list)
    for e in entries:
        by_sig[unesc(e[2])].append(e)

    def name_ok(d, decl):
        short = d.name.split('::')[-1]
        short = re.sub(r'_template_(\w+)$', r'<\1', short)
        return short in decl or d.name in decl

    fi = 0
    unmatched = []
    for d in defs:
        key = unesc(re.sub(r'(^|\|)#', r'\1', d.sig)) if d.kind == 'var' else unesc(d.sig)
        cands = [e for e in by_sig.get(key, []) if not e[4]]
        good = [e for e in cands if name_ok(d, e[3])] or cands
        if not good:
            unmatched.append(d)
            continue
        found = min(good, key=lambda e: (file_index[e[0]] < fi, abs(file_index[e[0]] - fi), e[1]))
        fi = file_index[found[0]]
        found[4] = True
        if not d.sig.startswith('#'):
            d.sig = found[2]   # the .zhl spelling, which --write replaces
        d.file, d.line, d.decl, d.decl_line = found[0], found[1], found[3], found[5]
        d.nohook = d.decl.lstrip().startswith('noHook') or 'DO_NOT_HOOK' in d.name
    seen_files = set()
    for d in defs:
        if d.file is not None and d.file not in seen_files:
            seen_files.add(d.file)
            d.first_in_file = True
    orphans = [e for e in entries if not e[4]]
    return defs, unmatched, orphans, bits


# --------------------------------------------------------------------------- targets

def split_params(text):
    depth, cur, out = 0, '', []
    for ch in text:
        if ch in '<(':
            depth += 1
        elif ch in '>)':
            depth -= 1
        if ch == ',' and depth == 0:
            out.append(cur)
            cur = ''
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return [p.strip() for p in out]


def decl_params(decl):
    """Parameter types from a .zhl declaration, without names and the this pointer."""
    m = re.search(r'\((.*)\)\s*;', decl)
    if not m:
        return None
    params = split_params(m.group(1))
    if params and re.search(r'\bthis\s*$', params[0]):
        params = params[1:]
    if params == ['void']:
        params = []
    return [norm_type(strip_name(p)) for p in params]


def strip_name(p):
    p = re.sub(r'=.*$', '', p).strip()
    m = re.match(r'^(.*?[\s\*&>])([A-Za-z_]\w*)$', p)
    if m and m.group(1).strip() and m.group(2) not in ('int', 'float', 'bool', 'char', 'double', 'long', 'short', 'unsigned'):
        return m.group(1)
    return p


def norm_type(t):
    t = t.replace('std::__cxx11::', 'std::').replace('std::basic_string<char, std::char_traits<char>, std::allocator<char> >', 'std::string')
    t = re.sub(r'\bconst\b', '', t)
    t = re.sub(r'\s+', '', t)
    return t


def base_type(t):
    t = re.sub(r'<.*>', '', t or '')
    return re.sub(r'[\s\*&]|\bconst\b|^struct|^class', '', t)


def nm_params(full):
    full = cmp.CLONE_SUFFIX_RE.sub('', full)
    m = re.search(r'\((.*)\)(\s*const)?$', full)
    if not m:
        return None
    ps = split_params(m.group(1))
    if ps == ['void']:
        ps = []
    return [norm_type(p) for p in ps]


def expected_short_names(name):
    parts = name.split('::')
    cls_ = parts[-2] if len(parts) >= 2 else ''
    meth = parts[-1]
    prefix = '::'.join(parts[:-1])
    if re.fullmatch(r'constructor\d*|constructorAbiCopy', meth):
        return [f'{prefix}::{cls_}']
    if re.fullmatch(r'destructor\d*', meth):
        return [f'{prefix}::~{cls_}']
    if meth.endswith('_orig'):
        return [name, name[:-len('_orig')]]
    return [name]


def body(b, off, n=768):
    """Function bytes with relocated and rel32 operands zeroed, for clone comparison."""
    nxt = min((o for o in b.addr_syms if off < o < off + n), default=off + n)
    out = bytearray(b.code[off:nxt])
    for r in b.relocs if hasattr(b, 'relocs') else ():
        pass
    i = 0
    while i < len(out):
        if out[i] in (0xe8, 0xe9) and i + 5 <= len(out):
            out[i + 1:i + 5] = b'\0\0\0\0'
            i += 5
        else:
            i += 1
    return bytes(out)


_callers_cache = {}


def callers(b, target):
    """Names (clone-normalized) of the functions with a direct call to target."""
    if id(b) not in _callers_cache:
        sites = defaultdict(set)
        code, n = b.code, len(b.code)
        starts = sorted(b.addr_syms)
        for m in re.finditer(b'\xe8', code):
            i = m.start()
            if i + 5 > n:
                continue
            t = i + 5 + struct.unpack_from('<i', code, i + 1)[0]
            if t in b.addr_syms:
                k = bisect.bisect_right(starts, i) - 1
                if k >= 0:
                    sites[t].add(starts[k])
        _callers_cache[id(b)] = sites
    out = set()
    for f in _callers_cache[id(b)].get(target, ()):
        out |= {clone_key(m) for m, _ in b.addr_syms[f]}
    return out


def call_order(b, func, family):
    end = min((o for o in b.addr_syms if o > func), default=len(b.code))
    seq = []
    for i in range(func, end - 4):
        if b.code[i] == 0xe8:
            t = i + 5 + struct.unpack_from('<i', b.code, i + 1)[0]
            if t in family and t not in seq:
                seq.append(t)
    return seq


def most_similar(ref_b, ref_off, b, cands, margin=0.03):
    import difflib
    cands = sorted(cands)
    # Who calls it survives a compiler change; the bytes do not.
    want = callers(ref_b, ref_off)
    if want:
        scored = sorted(((len(want & callers(b, c)) / len(want | callers(b, c)), c) for c in cands), reverse=True)
        if scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            return scored[0][1]
        # Clones called from the same function: the order of their first calls there.
        ref_fam = set(ref_b.addr_syms) & {o for o in ref_b.short_of(ref_off)}
        for key in sorted(want):
            rc, bc = ref_b.keyed.get(key, set()), b.keyed.get(key, set())
            if len(rc) != 1 or len(bc) != 1:
                continue
            rs, bs = call_order(ref_b, next(iter(rc)), ref_fam), call_order(b, next(iter(bc)), set(cands))
            if len(rs) == len(bs) and ref_off in rs:
                return bs[rs.index(ref_off)]
    ref = body(ref_b, ref_off)
    scored = sorted(((difflib.SequenceMatcher(None, ref, body(b, c), autojunk=False).ratio(), c) for c in cands),
                    reverse=True)
    if scored and scored[0][0] > 0.8 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= margin):
        return scored[0][1]
    return None


class TargetOracle:
    """Where a definition should land in each binary, from the binaries' symbols."""

    def __init__(self, bins, comment_ref=-1):
        self.bins = bins
        self.ref = bins[comment_ref]   # the binary the .zhl address comments refer to
        self.ref_idx = comment_ref % len(bins)
        self.claimed, self.claims = defaultdict(set), {}

    def claim_comments(self, defs):
        """Addresses that a definition's comment pins, so its overloads without one skip them."""
        self.claimed = defaultdict(set)
        self.claims = {}
        for d in defs:
            if d.kind == 'func' and not re.search(r'DO_NOT_HOOK|__STRUCT_OVERRIDE_ANCHOR', d.name):
                t = self.from_comment(d, strict=True)
                if t:
                    self.claims[id(d)] = t
                    for b, o in zip(self.bins, t):
                        self.claimed[id(b)].add(o)

    def set_intent(self, intent):
        """intent: id(def) -> offset in the reference binary that the original signature set
        bound it to. That binding, not the name, says which piece (main function or clone) is meant."""
        self.intent = intent

    def from_intent(self, d):
        per = self.intent_per_bin(d)
        if per is None:
            return None
        if 'missing' in per:
            return 'missing'
        if None in per:
            return None
        return per

    def intent_per_bin(self, d):
        """Per binary: the intended function, None if unclear, 'missing' if it has no counterpart."""
        off = getattr(self, 'intent', {}).get(id(d))
        if off is None:
            return None
        syms = self.ref.addr_syms.get(off)
        if not syms:
            return None
        keys = {clone_key(m) for m, _ in syms}
        family = self.ref.short_of(off)
        out = []
        for b in self.bins:
            if b is self.ref:
                out.append(off)
                continue
            hits = set()
            for k in keys:
                hits |= b.keyed.get(k, set())
            if len(hits) != 1:
                # Clone renumbered or reshaped: the same piece among the function's clones
                fam = set()
                for _, full in syms:
                    fam |= b.short.get(cmp.CLONE_SUFFIX_RE.sub('', full).split('(')[0], set())
                want = {tuple(nm_params(full) or ()) for _, full in syms}
                # The declaration may name the prototype of the newer builds (a parameter added since)
                declared = decl_params(d.decl)
                if declared is not None:
                    want.add(tuple(declared))
                fam = {o for o in fam if any(tuple(nm_params(f) or ()) in want for _, f in b.addr_syms[o])}
                is_clone = any(cmp.CLONE_SUFFIX_RE.search(full) for _, full in syms)
                if is_clone:
                    fam = {o for o in fam if any(cmp.CLONE_SUFFIX_RE.search(f) for _, f in b.addr_syms[o])}
                else:
                    fam = {o for o in fam if not any(cmp.CLONE_SUFFIX_RE.search(f) for _, f in b.addr_syms[o])}
                if not fam and is_clone:
                    # GCC split no piece off here: the whole function is the counterpart
                    whole = set()
                    for _, full in syms:
                        whole |= b.short.get(cmp.CLONE_SUFFIX_RE.sub('', full).split('(')[0], set())
                    whole = {o for o in whole if any(tuple(nm_params(f) or ()) in want for _, f in b.addr_syms[o])}
                    whole = {o for o in whole if not any(cmp.CLONE_SUFFIX_RE.search(f) for _, f in b.addr_syms[o])}
                    if len(whole) == 1:
                        fam = whole
                if not fam:
                    out.append('missing')
                    continue
                best = next(iter(fam)) if len(fam) == 1 else most_similar(self.ref, off, b, fam)
                out.append(best)
                continue
            out.append(hits.pop())
        return out

    def own_claim(self, b, d):
        t = self.claims.get(id(d))
        return {t[self.bins.index(b)]} if t else set()

    def from_comment(self, d, strict=False):
        """Targets from the declaration's address comment, carried over by symbol name.
        Unless strict, a build whose compiler cloned the function differently falls back to
        the one function of that plain name no other definition's comment claims."""
        m = re.search(r'//\s*([0-9a-fA-F]{6,})\b', d.decl)
        if not m:
            return None
        off = int(m.group(1), 16) - self.ref.vaddr
        syms = self.ref.addr_syms.get(off)
        if not syms:
            return None
        keys = {clone_key(mang) for mang, _ in syms}
        shorts = {cmp.CLONE_SUFFIX_RE.sub('', full).split('(')[0] for _, full in syms}
        out = []
        for b in self.bins:
            hits = set()
            for k in keys:
                hits |= b.keyed.get(k, set())
            if len(hits) != 1 and not strict:
                hits = set()
                for sh in shorts:
                    hits |= b.short.get(sh, set())
                hits -= self.claimed.get(id(b), set()) - {off if b is self.ref else None}
                # same overload only: the parameter list must agree
                want = {tuple(nm_params(full) or ()) for _, full in syms}
                hits = {h for h in hits if any(tuple(nm_params(f) or ()) in want for _, f in b.addr_syms[h])}
                if len(hits) > 1:
                    best = most_similar(self.ref, off, b, hits)
                    hits = {best} if best is not None else hits
            if len(hits) != 1:
                return None
            out.append(hits.pop())
        return out

    def candidates(self, b, d):
        offs = set()
        for n in expected_short_names(d.name):
            offs |= b.short.get(n, set())
            offs |= b.short.get('_' + n, set())
            if not offs and '::' in n:
                # nm -C cannot demangle stdcall-decorated symbols (...@4): match them raw
                key = 'N' + cmp.itanium_mangled(n) + 'E'
                for mang, off in b.mangled.items():
                    if key in mang and '@' in mang:
                        offs.add(off)
        offs -= self.claimed.get(id(b), set()) - self.own_claim(b, d)
        return offs

    def intentional_candidates(self, b, d):
        offs = set()
        for pat_z, pat_n in cmp.INTENTIONAL_MISMATCHES:
            if '{class_nm}' in pat_z or '{method_nm}' in pat_z:
                continue
            if not fnmatch.fnmatch(d.name, cmp.substitute_placeholders(pat_z, d.name)):
                continue
            want = cmp.substitute_placeholders(pat_n, d.name)
            if '{' in want:
                continue
            for short, s in b.short.items():
                if fnmatch.fnmatch(short, want):
                    offs |= s
        return offs

    def targets(self, d, current):
        """Returns (per-binary target offsets or None, note)."""
        if d.kind == 'func' and d.nohook and re.search(r'DO_NOT_HOOK|__STRUCT_OVERRIDE_ANCHOR', d.name):
            # Hand-made anchors keep their place; that only matters for what chains from them.
            if 'anchor before' not in d.decl:
                if None not in current:
                    return list(current), 'anchor'
                # On a function start in the reference build: the same function elsewhere
                r = current[self.ref_idx]
                if r is not None and r in self.ref.addr_syms:
                    mang = self.ref.addr_syms[r][0][0]
                    pos = [b.mangled.get(mang) for b in self.bins]
                    if None not in pos:
                        return pos, 'anchor'
            return None, 'unchecked'
        if d.kind != 'func':
            return None, 'unchecked'
        via_comment = self.from_comment(d)
        if via_comment:
            return via_comment, 'comment'
        via_intent = self.from_intent(d)
        if via_intent == 'missing':
            return None, 'missing: the intended piece has no counterpart in some builds'
        if via_intent:
            return via_intent, 'intent'
        per_bin = [self.candidates(b, d) for b in self.bins]
        if not all(per_bin):
            per_bin = [c or self.intentional_candidates(b, d) for b, c in zip(self.bins, per_bin)]
        numbered = re.match(r'(.*\D)(\d+)$', d.name)
        r = self.ref_idx
        if not all(per_bin) and numbered and current[r] is not None:
            # Name1/Name2 for GCC clones of one function: the reference build's current match
            # names the clone, the most similar clone of the same function is it elsewhere.
            ref_short = {cmp.CLONE_SUFFIX_RE.sub('', full).split('(')[0]
                         for _, full in self.ref.addr_syms.get(current[r], ())}
            if numbered.group(1) in ref_short:
                out = []
                for b in self.bins:
                    cl = b.short.get(numbered.group(1), set())
                    out.append(current[r] if b is self.ref else most_similar(self.ref, current[r], b, cl))
                if all(o is not None for o in out):
                    return out, 'clone'
        if not all(per_bin):
            present = [b.name for b, c in zip(self.bins, per_bin) if c]
            if present:
                return None, 'missing in ' + ', '.join(b.name for b, c in zip(self.bins, per_bin) if not c)
            return None, 'not in symbols'
        # Current binding is on a candidate everywhere and it is the same symbol: keep it.
        if all(c is not None and c in cands for c, cands in zip(current, per_bin)):
            mang = [frozenset(m for m, _ in b.addr_syms[c]) for b, c in zip(self.bins, current)]
            if all(mang[0] & m for m in mang[1:]) and self.params_ok(d, self.bins[0], current[0], per_bin[0]):
                return list(current), 'ok'
        choice = self.pick(d, per_bin)
        if choice is None:
            return None, 'ambiguous: ' + '; '.join(
                ', '.join(b.describe(o) for o in sorted(c)) for b, c in zip(self.bins, per_bin))
        return choice, 'resolved'

    def params_ok(self, d, b, off, cands):
        if len(cands) == 1:
            return True
        want = decl_params(d.decl)
        if want is None:
            return True
        have = [nm_params(full) for _, full in b.addr_syms[off]]
        return any(h is not None and len(h) == len(want) for h in have)

    def pick(self, d, per_bin):
        """Choose one symbol present in every binary."""
        if all(len(c) == 1 for c in per_bin):
            # One function of that name per build; the compilers may clone it differently.
            return [next(iter(c)) for c in per_bin]
        ref_cands = per_bin[self.ref_idx]
        options = []
        for off in sorted(ref_cands):
            for mang, full in self.ref.addr_syms[off]:
                addrs = []
                for b in self.bins:
                    a = b.mangled.get(mang)
                    addrs.append(a)
                if all(a is not None for a in addrs):
                    options.append((off, mang, full, addrs))
        if not options:
            return None
        names_at = defaultdict(set)
        for o in options:
            names_at[tuple(o[3])].add(o[1])
        uniq = {tuple(o[3]): o for o in options}
        options = list(uniq.values())
        if len(options) == 1:
            return options[0][3]
        # Address comment in the .zhl declaration (newest binary)
        m = re.search(r'//\s*([0-9a-fA-F]{6,})', d.decl)
        if m:
            want = int(m.group(1), 16) - self.ref.vaddr
            hit = [o for o in options if o[0] == want]
            if len(hit) == 1:
                return hit[0][3]
        want = decl_params(d.decl)
        if want is not None:
            exact = [o for o in options if nm_params(o[2]) == want]
            if len(exact) == 1:
                return exact[0][3]
            count = [o for o in options if (nm_params(o[2]) or [None] * 99).__len__() == len(want)]
            if len(count) == 1:
                return count[0][3]
            # Same arity: the most parameters whose base type (no const, */&, template args) agrees
            scored = sorted(((sum(base_type(a) == base_type(b) for a, b in zip(want, nm_params(o[2]))), o)
                             for o in count), key=lambda x: -x[0])
            if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                return scored[0][1][3]
        # Destructors: D1 (complete object) is what ZHL calls destructor, D0 deleting.
        meth = d.name.split('::')[-1]
        if meth.startswith('destructor'):
            kind = {'destructor': 'D1', 'destructor1': 'D0', 'destructor2': 'D2'}.get(meth)
            hit = [o for o in options if any(n.endswith(f'{kind}Ev') for n in names_at[tuple(o[3])])]
            if len(hit) == 1:
                return hit[0][3]
        if meth.startswith('constructor'):
            hit = [o for o in options if 'C1E' in o[1] or 'C2E' in o[1]]
            addrs = {tuple(o[3]) for o in hit}
            if len(addrs) == 1:
                return list(addrs.pop())
        return None


# --------------------------------------------------------------------------- generation

def masked_bytes(bins, targets, length=MAXLEN):
    """Bytes at the targets, wildcarded where builds differ or an operand is relocatable."""
    ref, rt = bins[-1], targets[-1]
    mask = [True] * length
    vals = list(ref.code[rt:rt + length])
    for b, t in zip(bins, targets):
        other = b.code[t:t + length]
        for i in range(min(length, len(other))):
            if other[i] != vals[i]:
                mask[i] = False
    # Exact relocations where the format has them (PE)
    for b, t in zip(bins, targets):
        if b.relocs:
            for i in range(length):
                if t + i in b.relocs:
                    for j in range(i, min(i + 4, length)):
                        mask[j] = False
    # Relocatable operands, decoded on every binary
    for b, t in zip(bins, targets):
        o = 0
        while o < length:
            n, (op, op2, modrm, flags, _) = b.insn(t + o)
            if n <= 0 or flags & F_ERROR:
                break
            imm = (1 if flags & F_IMM8 else 0) + (2 if flags & F_IMM16 else 0) + \
                  (4 if flags & F_IMM32 else 0) + (8 if flags & F_IMM64 else 0)
            end = o + n
            if flags & F_RELATIVE and flags & F_IMM32:
                for i in range(end - 4, end):
                    if i < length:
                        mask[i] = False
            elif flags & F_IMM32 or flags & F_IMM64:
                sz = 8 if flags & F_IMM64 else 4
                v = int.from_bytes(b.code[t + end - sz:t + end], 'little')
                if b.image_lo <= v < b.image_hi:
                    for i in range(end - sz, end):
                        if i < length:
                            mask[i] = False
            if flags & F_DISP32:
                dpos = end - imm - 4
                rip = b.bits == 64 and flags & F_MODRM and (modrm & 0xC7) == 0x05
                v = int.from_bytes(b.code[t + dpos:t + dpos + 4], 'little')
                if rip or b.image_lo <= v < b.image_hi:
                    for i in range(dpos, dpos + 4):
                        if 0 <= i < length:
                            mask[i] = False
            o = end
    return [v if m else None for v, m in zip(vals, mask)]


def unesc(sig):
    """A signature as written in a .zhl: '?' needs no escape there, the generator adds it."""
    return sig.replace('\\?', '?')


def fmt(pattern, chain, noret, start=0):
    s = ''.join('??' if b is None else f'{b:02x}' for b in pattern)
    if start:
        s = s[:2 * start] + '>' + s[2 * start:]
    return ('!' if noret else '') + ('.' if chain else '') + s


MAX_PREFIX = 8   # '>': bytes before the function start (padding, end of the previous function)


def prefix_bytes(bins, targets, k):
    """The k bytes before the targets, wildcarded where builds differ or a relocation covers them."""
    out = []
    for i in range(k):
        offs = [t - k + i for t in targets]
        if min(offs) < 0:
            return None
        vals = {b.code[o] for b, o in zip(bins, offs)}
        reloc = any(b.relocs and any(o - j in b.relocs for j in range(4)) for b, o in zip(bins, offs))
        out.append(None if len(vals) > 1 or reloc else vals.pop())
    return out


def first_match(b, rx, start, endpos):
    m = rx.search(b.code, start, endpos)
    return m.start() if m else None


MAX_WILDCARD_RUN = 16


def usable_prefix(pat):
    """The pattern up to the first run of more than MAX_WILDCARD_RUN wildcards: past such a run
    the builds have nothing in common and a match there is luck."""
    run = 0
    for i, x in enumerate(pat):
        run = run + 1 if x is None else 0
        if run > MAX_WILDCARD_RUN:
            return pat[:i - run + 1]
    return pat


def fragile(sig_text):
    """A leading wildcard or an over-long wildcard run, in the primary or the alternative."""
    if len(sig_text) > MAX_SIG_CHARS:
        return True
    for part in sig_text.split('|'):
        pat = Sig.parse(part).pattern
        if pat and (pat[0] is None or len(usable_prefix(pat)) < len(pat)):
            return True
    return False


def generate(bins, states, targets, chain, noret, maxlen=MAXLEN, exclude=()):
    """Shortest signature whose first match from the scan start is the target in every binary,
    with a '>' prefix of bytes before the target where that is shorter.
    exclude: (binary, start) pairs in which the signature must not match at all."""
    body = masked_bytes(bins, targets, maxlen)
    starts = [st.last if chain else 0 for st in states]
    if not body or (chain and any(t < s for t, s in zip(targets, starts))):
        return None
    best = None
    for k in range(MAX_PREFIX + 1):
        if best is not None and 2 * k + 1 >= len(best):
            break
        pre = prefix_bytes(bins, targets, k) if k else []
        if pre is None:
            break
        if chain and any(t - k < s for t, s in zip(targets, starts)):
            break
        s = _generate_at(bins, starts, targets, chain, noret, pre + body, k, maxlen, exclude)
        if s and (best is None or len(s) < len(best)):
            best = s
    return best


def _generate_at(bins, starts, targets, chain, noret, pat, k, maxlen, exclude):
    if not pat or pat[0] is None:
        return None
    pat = usable_prefix(pat)
    pat = pat[:min(maxlen + k, (MAX_SIG_CHARS - 3) // 2)]
    if len(pat) < k:
        return None
    # Longer patterns only lose matches: the length one binary needs holds for those before it
    L, cache = max(1, k), {}
    for b, s, t in zip(bins, starts, targets):
        L = min_len_clear(b, pat, t - k, s, t - k if chain else len(b.code) - 1, L, cache)
        if L is None:
            return None
    for b, s in exclude:
        L = min_len_clear(b, pat, -1, s, len(b.code) - 1, L, cache)
        if L is None:
            return None
    while L <= len(pat) and pat[L - 1] is None:
        L += 1
    return fmt(pat[:L], chain, noret, k) if L <= len(pat) else None


ALIGN = 16
LONG_SIG = 24   # chained signatures longer than this also try an anchor


def anchor_candidates(bins, states, targets, max_back=8, per_group=4):
    """Per-binary positions for a noHook anchor: 16-byte aligned, after the chain start, before the target.
    Function starts between them come first, then target - 16*k. Builds of different compilers may
    each use their own function (the anchor signature is then a group split)."""
    import itertools
    groups = defaultdict(list)
    for i, b in enumerate(bins):
        groups[b.compiler].append(i)
    opts_by_group = []
    for idx in groups.values():
        r = bins[idx[0]]
        opts = []
        lo = bisect.bisect_left(r.sym_addrs, states[idx[0]].last)
        hi = bisect.bisect_left(r.sym_addrs, targets[idx[0]])
        for off in reversed(r.sym_addrs[lo:hi]):
            for mang, _ in r.addr_syms[off]:
                pos = tuple(bins[i].mangled.get(mang) for i in idx)
                if None not in pos and pos not in opts:
                    opts.append(pos)
                break
            if len(opts) >= per_group:
                break
        for k in range(1, max_back + 1):
            pos = tuple(targets[i] - ALIGN * k for i in idx)
            if pos not in opts:
                opts.append(pos)
        opts_by_group.append((idx, opts))
    seen = set()
    for combo in itertools.product(*[o for _, o in opts_by_group]):
        key = [None] * len(bins)
        for (idx, _), pos in zip(opts_by_group, combo):
            for i, p in zip(idx, pos):
                key[i] = p
        key = tuple(key)
        if key not in seen:
            seen.add(key)
            yield key


def generate_anchor(bins, states, targets, noret, depth=2):
    """Best ([(anchor sig, positions), ...], signature) to reach targets behind aligned noHook anchors.
    An anchor that cannot be reached directly may itself sit behind another (up to depth)."""
    snap = [(st.last, st.last_start) for st in states]

    def restore():
        for st, (l, ls) in zip(states, snap):
            st.last, st.last_start = l, ls

    def cost(chain, main):
        return sum(sig_len(a) for a, _ in chain) + sig_len(main) + 4 * len(chain)

    best = None
    for pos in anchor_candidates(bins, states, targets):
        if any((b.vaddr + p) % ALIGN or p < st.last or p >= t
               for b, p, st, t in zip(bins, pos, states, targets)):
            continue
        restore()
        chain = []
        asig = generate(bins, states, list(pos), True, True, maxlen=32)
        if not asig:
            restore()
            asig = generate_split(bins, states, list(pos), True, True)
            if asig and sig_len(asig) > 48:
                asig = None
        if not asig and depth > 1:
            sub = generate_anchor(bins, states, list(pos), True, depth - 1)
            if sub:
                chain, asig = sub
                for c, _ in chain:
                    [scan(st, c) for st in states]
        if not asig or [scan(st, asig) for st in states] != list(pos):
            continue
        chain = chain + [(asig, list(pos))]
        main = generate(bins, states, targets, True, noret) or generate_split(bins, states, targets, True, noret)
        if main and (best is None or cost(chain, main) < cost(*best)):
            best = (chain, main)
    restore()
    return best


def generate_absolute_anchor(bins, states, targets, noret, max_funcs=6):
    """Where no chain reaches the target (first signature of a file, functions reordered by the
    compiler, identical siblings in between): an absolute unique noHook anchor on an aligned
    function start shortly before the target, then a chain to it. Each compiler group may anchor
    on a different function; the anchor is then a group split 'A|B'."""
    snap = [(st.last, st.last_start) for st in states]

    def restore():
        for st, (l, ls) in zip(states, snap):
            st.last, st.last_start = l, ls

    groups = defaultdict(list)
    for i, b in enumerate(bins):
        groups[b.compiler].append(i)
    per_group = []
    for idx in groups.values():
        r = bins[idx[0]]
        hi = bisect.bisect_left(r.sym_addrs, targets[idx[0]])
        opts = []
        for off in reversed(r.sym_addrs[max(0, hi - 40):hi]):
            for mang, _ in r.addr_syms[off]:
                pos = [bins[i].mangled.get(mang) for i in idx]
                if None in pos or any((bins[i].vaddr + p) % ALIGN or p >= targets[i] for i, p in zip(idx, pos)):
                    continue
                opts.append(dict(zip(idx, pos)))
                break
            if len(opts) >= max_funcs:
                break
        per_group.append(opts)
    if os.environ.get('ZHL_DEBUG_ANCHOR'):
        print('   absanchor groups', [len(g) for g in per_group])
    if not all(per_group):
        return None
    import itertools
    best = None
    for combo in itertools.product(*per_group):
        pos = [None] * len(bins)
        for part in combo:
            for i, p in part.items():
                pos[i] = p
        restore()
        asig = generate(bins, states, pos, False, True, maxlen=64)
        if not asig:
            restore()
            asig = generate_split(bins, states, pos, False, True)
        restore()
        if not asig or len(asig) > MAX_SIG_CHARS or [scan(st, asig) for st in states] != pos:
            continue
        main = generate(bins, states, targets, True, noret)
        chain = [(asig, pos)]
        if not main:
            main = generate_split(bins, states, targets, True, noret)
            if main and len(main) > MAX_SIG_CHARS:
                main = None
        if not main:
            # Identical copies between anchor and target: a further, chained anchor on them.
            after = [(st.last, st.last_start) for st in states]
            sub = generate_anchor(bins, states, targets, noret, depth=2)
            for st, (l, ls) in zip(states, after):
                st.last, st.last_start = l, ls
            if sub:
                chain, main = chain + sub[0], sub[1]
        if os.environ.get('ZHL_DEBUG_ANCHOR'):
            print('   absanchor', [hex(b.vaddr + p) for b, p in zip(bins, pos)], asig, '->', main)
        if main:
            c = sum(sig_len(a) + 4 for a, _ in chain) + sig_len(main)
            if best is None or c < best[0]:
                best = (c, chain, main)
    restore()
    return (best[1], best[2]) if best else None


def split_groups(bins, targets):
    """Builds grouped by the code at the target: identical first bytes (operands masked) belong
    together. Falls back to one group per compiler."""
    clusters = defaultdict(list)
    for i, (b, t) in enumerate(zip(bins, targets)):
        clusters[tuple(masked_bytes([b], [t], 12))].append(i)
    groups = list(clusters.values())
    if len(groups) < 2:
        by_cc = defaultdict(list)
        for i, b in enumerate(bins):
            by_cc[b.compiler].append(i)
        groups = list(by_cc.values())
    return groups


def generate_split(bins, states, targets, chain, noret, every=False):
    """'A|B[|C]': each alternative is found in its own group of builds and nowhere in the groups
    after it, which therefore fall through to their own alternative."""
    import itertools
    groups = split_groups(bins, targets)
    if not 2 <= len(groups) <= 3:
        return None
    pick = lambda idx, xs: [xs[i] for i in idx]
    starts = [st.last if chain else 0 for st in states]
    best = None
    found = []
    for order in itertools.permutations(groups):
        parts = []
        for k, g in enumerate(order):
            later = [i for h in order[k + 1:] for i in h]
            excl = [(bins[i], starts[i]) for i in later]
            p = generate(pick(g, bins), pick(g, states), pick(g, targets), chain, noret, exclude=excl)
            if not p:
                break
            parts.append(p)
        else:
            sig = '|'.join(parts)
            if len(sig) <= MAX_SIG_CHARS:
                found.append(sig)
                if best is None or len(sig) < len(best):
                    best = sig
    return found if every else best


# --------------------------------------------------------------------------- '^' and '*' signatures

def _rx_for(pat, L, cache):
    rx = cache.get(L)
    if rx is None:
        rx = cache[L] = Rx(pat[:L])
    return rx


def min_len_clear(b, pat, st, lo, hi, L=1, cache=None):
    """Smallest length >= L for which pat has no match starting in [lo, hi] other than at st
    (pat is the masked code at st), or None."""
    code, n = b.code, len(b.code)
    cache = {} if cache is None else cache
    q = lo
    while q <= hi:
        m = _rx_for(pat, L, cache).search(code, q, min(n, hi + L))
        if not m:
            break
        c = m.start()
        if c == st:
            q = c + 1
            continue
        while L <= len(pat) and c + L <= n and (pat[L - 1] is None or code[c + L - 1] == pat[L - 1]):
            L += 1
        if L > len(pat):
            return None
        q = c + 1
    return L


def shortest(bins, pats_at, ranges, pat):
    """Shortest prefix of pat (non-wildcard first and last byte) whose first match in each binary's
    range is its site: ranges are (lo, hi) per binary, sites pats_at."""
    if not pat or pat[0] is None:
        return None
    L, cache = 1, {}
    # Longer patterns only lose matches: the length one binary needs holds for those before it
    for b, st, (lo, hi) in zip(bins, pats_at, ranges):
        if st < lo or st > hi:
            return None
        L = min_len_clear(b, pat, st, lo, hi, L, cache)
        if L is None:
            return None
    while L <= len(pat) and pat[L - 1] is None:
        L += 1
    return L if L <= len(pat) else None


def scan_ranges(bins, states, sites, mode):
    """(lo, hi) per binary of the positions the scanner tries before reaching the site, for the
    forward chained ('.'), absolute unique (''), backward ('^') and chained backward ('.^') scans."""
    out = []
    for b, st, s in zip(bins, states, sites):
        n = len(b.code)
        if mode == '.':
            out.append((st.last, s))
        elif mode == '':
            out.append((0, n - 1))
        elif mode == '^':
            out.append((s, n - 1))
        else:
            out.append((s, st.last_start - 1))
    return out


def h(xs):
    return ''.join('??' if x is None else f'{x:02x}' for x in xs)


def generate_backward(bins, states, targets, noret, modes=('^', '.^')):
    """'^' signatures at the targets: found walking back from the end of the code, or with '.'
    from the start of the last match. Only what lies behind the target has to differ."""
    pat = usable_prefix(masked_bytes(bins, targets, MAXLEN))
    pat = pat[:(MAX_SIG_CHARS - 4) // 2]
    out = []
    for mode in modes:
        L = shortest(bins, targets, scan_ranges(bins, states, targets, mode), pat)
        if L:
            out.append(('!' if noret else '') + mode + h(pat[:L]))
    return out


_insn_starts = {}


def insn_start(b, off):
    """Whether off starts an instruction, decoding from the function around it."""
    f = b.func_of(off)
    if f is None or off - f > 0x4000:
        return False
    key = (id(b), f)
    starts = _insn_starts.get(key)
    if starts is None or (starts and max(starts) < off):
        starts = set()
        o = f
        while o <= off + 64 and o < len(b.code):
            n, _ = b.insn(o)
            if n <= 0:
                break
            starts.add(o)
            o += n
        _insn_starts[key] = starts
    return off in starts


_rel_sites = {}


def rel32_sites(b, target):
    """Instruction aligned call/jmp rel32 sites (offset of the opcode) whose target is target."""
    idx = _rel_sites.get(id(b))
    if idx is None:
        idx = defaultdict(list)
        code, n = b.code, len(b.code)
        for m in re.finditer(b'[\xe8\xe9]', code):
            i = m.start()
            if i + 5 > n:
                continue
            t = i + 5 + struct.unpack_from('<i', code, i + 1)[0]
            if 0 <= t < n and t in b.addr_syms:
                idx[t].append(i)
        _rel_sites[id(b)] = idx
    return [i for i in idx.get(target, ()) if insn_start(b, i)]


def site_keys(b, sites):
    """(caller without clone number, opcode, n-th site to the target in that caller) per site."""
    out = {}
    count = defaultdict(int)
    for i in sorted(sites):
        f = b.func_of(i)
        if f is None or not b.addr_syms.get(f):
            continue
        caller = clone_key(b.addr_syms[f][0][0])
        k = (caller, b.code[i], count[(caller, b.code[i])])
        count[(caller, b.code[i])] += 1
        out[k] = i
    return out


MAX_PREFIX = 12
FOLLOW_PENALTY = 4      # '*' depends on a caller as well
ANCHOR_COST = 24        # characters an added noHook anchor line counts as
CHAR_WEIGHT = 64        # scanner positions one signature character counts as (per binary)
IMPROVE_MIN_COST = 4096 # per binary: signatures cheaper than this stay
IMPROVE_RATIO = 0.8     # a replacement has to cost at most this part
MAX_FOLLOW_SITES = 24
# Without '~' the chain goes on from the caller ('.') and from the target ('.^')
FOLLOW_MODES = ('~', '^~', '.~', '.^~', '', '^', '.', '.^')


def generate_follow(bins, states, targets, modes=('~', '^~', '.~', '.^~'), limit=None):
    """'*' signatures: a call (or jmp) to the target, the rel32 after it is the capture.
    '~' leaves the chain where it was, the next signature goes on from the one before."""
    per_bin = [site_keys(b, rel32_sites(b, t)) for b, t in zip(bins, targets)]
    common = set(per_bin[0])
    for k in per_bin[1:]:
        common &= set(k)
    if not common or len(common) > MAX_FOLLOW_SITES:
        return []
    best = {}
    for key in sorted(common):
        sites = [k[key] for k in per_bin]
        for pre in range(0, MAX_PREFIX + 1):
            starts = [s - pre for s in sites]
            if any(p < 0 for p in starts) or not all(insn_start(b, p) for b, p in zip(bins, starts)):
                continue
            pat = masked_bytes(bins, starts, pre + 5 + 40)
            if pat[pre] is None:
                continue
            pat[pre + 1:pre + 5] = [None] * 4
            pat = usable_prefix(pat)
            if len(pat) < pre + 5:
                continue
            pat = pat[:(MAX_SIG_CHARS - 8) // 2]
            for mode in modes:
                scanmode = mode.replace('~', '')
                L = shortest(bins, starts, scan_ranges(bins, states, starts, scanmode), pat)
                if not L:
                    continue
                L = max(L, pre + 5)
                while L < len(pat) and pat[L - 1] is None:
                    L += 1
                text = mode + '*' + h(pat[:pre + 1]) + '(????????)' + h(pat[pre + 5:L])
                if mode not in best or len(text) < len(best[mode]):
                    best[mode] = text
    return sorted(best.values(), key=len)


def captures(sig_text):
    """(byte offset, length) of every capture in the primary pattern."""
    body = sig_text.replace('\\?', '?').split('|')[0]
    clean = re.sub(r'[^0-9a-fA-F?()]', '', body)
    out, i, k, cap = [], 0, 0, None
    while k < len(clean):
        if clean[k] == '(':
            cap = i
            k += 1
        elif clean[k] == ')':
            out.append((cap, i - cap))
            k += 1
        else:
            i += 1
            k += 2
    return out


def var_value_targets(bins, ref_idx, ref_value):
    """The data address a captured pointer names, carried to every binary by symbol name."""
    r = bins[ref_idx]
    i = bisect.bisect_right(r.data_addrs, ref_value) - 1
    if i < 0:
        return None
    base = r.data_addrs[i]
    name, delta = r.data_syms[base], ref_value - base
    out = []
    for b in bins:
        a = b.data_by_name.get(name)
        if a is None:
            return None
        out.append(a + delta)
    return out


def fmt_capture(pat, cap, chain):
    """Signature text with a 4 byte capture at cap; '!' keeps the next chain start right after it."""
    h = lambda xs: ''.join('??' if x is None else f'{x:02x}' for x in xs)
    return ('.!' if chain else '!') + h(pat[:cap]) + '(????????)' + h(pat[cap + 4:])


def _var_sig_for(bins, sites, chain_from=None, exclude=(), maxlen=48):
    """Shortest capture signature at the per-binary reference sites. With chain_from (per-binary
    scan start) its first match from there must be the site; otherwise it is absolute and the
    first match in the section."""
    best = None
    for k in range(0, 8):
        starts = [p - k for p in sites]
        if any(st < 0 for st in starts):
            continue
        if chain_from and any(st < c for st, c in zip(starts, chain_from)):
            continue
        pat = masked_bytes(bins, starts, maxlen)
        pat[k:k + 4] = [None] * 4
        pat = usable_prefix(pat)
        for L in range(k + 4, len(pat) + 1):
            if pat[0] is None:
                break
            rx = Rx(pat[:L])
            froms = chain_from or [0] * len(bins)
            if all(first_match(b, rx, f, st + L) == st for b, st, f in zip(bins, starts, froms)) and \
                    all(first_match(b, rx, f, len(b.code)) is None for b, f in exclude):
                if best is None or L < best[0]:
                    best = (L, fmt_capture(pat[:L], k, bool(chain_from)))
                break
    return best[1] if best else None


def generate_var(bins, states, vas, chain_ok=True):
    """Capture signature for vas (one data address per binary): chained from the previous match
    when possible, else absolute. Reference sites are paired across builds by enclosing function
    and order; compiler groups may need a split 'A|B'."""
    def site_keys(b, va):
        keys, seen = {}, defaultdict(int)
        for p in b.data_refs(va):
            f = b.func_of(p)
            fk = clone_key(b.addr_syms[f][0][0]) if f is not None else '?'
            keys[(fk, seen[fk])] = p
            seen[fk] += 1
        return keys
    per = [site_keys(b, va) for b, va in zip(bins, vas)]
    starts = [st.last for st in states]

    def best_for(idx, chain, exclude=()):
        ks = set(per[idx[0]]).intersection(*[per[i] for i in idx[1:]])
        res = None
        for key in sorted(ks):
            sg = _var_sig_for([bins[i] for i in idx], [per[i][key] for i in idx],
                              [starts[i] for i in idx] if chain else None,
                              [(bins[i], starts[i] if chain else 0) for i in exclude])
            if sg and (res is None or sig_len(sg) < sig_len(res)):
                res = sg
        return res
    every = list(range(len(bins)))
    chains = (True, False) if chain_ok else (False,)
    for chain in chains:
        sig = best_for(every, chain)
        if sig:
            return sig
    groups = defaultdict(list)
    for i, b in enumerate(bins):
        groups[b.compiler].append(i)
    if len(groups) != 2:
        return None
    ga, gb = list(groups.values())
    for chain in chains:
        for a, b_ in ((ga, gb), (gb, ga)):
            pa = best_for(a, chain, b_)
            pb = best_for(b_, chain) if pa else None
            if pa and pb and len(pa) + len(pb) + 1 <= MAX_SIG_CHARS:
                return pa + '|' + pb
    return None


def sig_len(text):
    """Pattern bytes of all alternatives together."""
    return sum(len(Sig.parse(part).pattern) for part in text.split('|'))


def is_unique(bins, text):
    s = Sig.parse(text)
    rx = s.regex()
    return all(rx.count(b.code) == 1 for b in bins) if s.pattern else False


# --------------------------------------------------------------------------- driver

def original_intent(args, defs, ref):
    """Where the original signature set (args.intent_dir) binds each function on the reference
    binary, matched to the current definitions by name and occurrence."""
    cpp_name, _, bits, header, triple = PLATFORMS[args.platform]
    saved = PLATFORMS[args.platform]
    PLATFORMS[args.platform] = (cpp_name, args.intent_dir, bits, header, triple)
    global GEN_DIR
    gen = GEN_DIR
    GEN_DIR = gen / 'intent'
    try:
        regenerate(args.platform)
        old = load_definitions(args.platform)[0]
    finally:
        PLATFORMS[args.platform] = saved
        GEN_DIR = gen
    st = ScanState(ref)
    by_name = defaultdict(list)
    for d in old:
        h = scan(st, d.sig)
        if d.kind == 'func':
            by_name[d.name].append(h)
    seen = defaultdict(int)
    intent = {}
    for d in defs:
        if d.kind != 'func':
            continue
        k = seen[d.name]
        seen[d.name] += 1
        hs = by_name.get(d.name, [])
        if k < len(hs) and hs[k] is not None:
            intent[id(d)] = hs[k]
    return intent


def regenerate(platform):
    cpp_name, zhl_dir, _, header, triple = PLATFORMS[platform]
    out = GEN_DIR / platform
    out.mkdir(parents=True, exist_ok=True)
    funcs = Path('..') / 'test' / 'functions'
    subprocess.run([os.environ.get('LUA', 'lua'), 'parsefuncs.lua', str(funcs / header), str(funcs / zhl_dir),
                    str(out / cpp_name), str(out / cpp_name.replace('.cpp', '.h')), triple,
                    '10609' if zhl_dir.endswith('1.6.9') else '10612,10613,10614' if platform == 'WIN32' else '10612,10613'],
                   cwd=HERE / 'lua', check=True, stdout=subprocess.DEVNULL)


def run(args):
    if not args.no_regen:
        regenerate(args.platform)
    defs, unmatched, orphans, bits = load_definitions(args.platform)
    bins = [Binary(p, bits) for p in args.binaries]
    oracle = TargetOracle(bins, args.comment_ref)
    oracle.claim_comments(defs)
    if args.intent_dir:
        oracle.set_intent(original_intent(args, defs, bins[oracle.ref_idx]))
    print(f'{len(defs)} definitions, {len(orphans)} .zhl signatures not in the generated code, '
          f'{len(unmatched)} generated definitions not found in .zhl')
    for e in orphans:
        print(f'  orphan {e[0].name}:{e[1] + 1}: "{e[2]}"  {e[3].strip()[:80]}')
    for d in unmatched:
        print(f'  unmatched {d.name} "{d.sig}"')

    # Pass 1: the signatures exactly as they are.
    orig_states = [ScanState(b) for b in bins]
    orig_hits = []
    for d in defs:
        orig_hits.append([scan(st, d.sig) for st in orig_states])

    # Where each vtable declaration has to point: the vptr of its class (VTableSig_X / VTable_X)
    with_syms = [b for b in bins if b.vtables()]
    for x, b in enumerate(bins):
        if not b.vtables() and with_syms:
            r = bins.index(with_syms[-1])
            b.find_vtables(bins[r], {h[r]: h[x] for h in orig_hits if h[r] is not None and h[x] is not None})
    vt_want = {}
    for idx, d in enumerate(defs):
        m = re.match(r'(?:VTableSig_|VTable_)(\w+)$', d.name)
        if d.sig.startswith('#') and Sig.parse(d.sig).pattern and m:
            cls = m.group(1)
            if all(cls in b.vtables() for b in bins):
                vt_want[idx] = [b.vtables()[cls][0] - b.vaddr for b in bins]

    # Pass 2: walk again, replacing what is wrong / unchained / too long.
    states = [ScanState(b) for b in bins]
    seen_hits = {}
    seen_notes = {}
    changes, problems, var_changes, var_report, anchors, removals = {}, [], [], [], [], []
    stats = defaultdict(int)
    eff_sig, snaps, tgts = {}, {}, {}

    def restore(snap):
        for st, (l, ls) in zip(states, snap):
            st.last, st.last_start = l, ls

    var_values = {}   # id(def) -> per-binary data address it must capture
    var_inserts = []  # (follower definition, signature) for followers that get their own line
    var_ok_ids = set()

    def fix_variable(d, idx, cur):
        """Variables whose signature fails or captures something else in a build: a new
        absolute signature per variable (followers of a multi-capture signature get their own)."""
        r = oracle.ref_idx
        if id(d) not in var_values:
            if d.sig == '':
                return False
            hit = orig_hits[idx][r]
            if hit is None:
                return False
            caps = captures(d.sig)
            if not caps or any(ln != 4 for _, ln in caps):
                return False
            k = idx
            for c, _ in caps:
                if k >= len(defs) or (k > idx and (defs[k].kind != 'var' or defs[k].sig != '')):
                    break
                ref_val = struct.unpack_from('<I', bins[r].code, hit + c)[0]
                var_values[id(defs[k])] = var_value_targets(bins, r, ref_val)
                k += 1
        vas = var_values.get(id(d))
        if not vas:
            return False
        if id(d) in var_ok_ids:
            stats['var_ok'] += 1
            return True
        # Keep a signature whose captures all hold the right addresses in every build
        if d.sig and all(c is not None for c in cur):
            members = [d] + [defs[k] for k in range(idx + 1, min(len(defs), idx + 8))
                             if defs[k].kind == 'var' and defs[k].sig == '']
            members = members[:len(captures(d.sig))]
            ok = True
            for b, pos in zip(bins, cur):
                good = False
                for part in eff_sig[idx].split('|'):
                    cp = captures(part)
                    if len(cp) >= len(members) and all(
                            var_values.get(id(m)) and pos + c + 4 <= len(b.code) and
                            struct.unpack_from('<I', b.code, pos + c)[0] == var_values[id(m)][bins.index(b)]
                            for m, (c, _) in zip(members, cp)):
                        good = True
                ok &= good
            if ok and not fragile(eff_sig[idx]):
                var_ok_ids.update(id(m) for m in members)
                stats['var_ok'] += 1
                return True
        restore(snaps[idx])
        new = generate_var(bins, states, vas)
        if not new:
            problems.append((d, 'NO VARIABLE SIGNATURE FOUND (target ' + ', '.join(
                b.describe_data(v) for b, v in zip(bins, vas)) + ')', cur, None))
            return True
        restore(snaps[idx])
        got = [scan(st, new) for st in states]
        eff_sig[idx] = new
        if d.sig == '':
            var_inserts.append((d, new))
        else:
            changes[idx] = (d, 'variable', d.sig, new, cur, got)
        stats['changed_variable'] += 1
        return True

    def snapshot():
        return [(st.last, st.last_start) for st in states]

    def cost_of(seq, base, nxt):
        """Scanner movement over all binaries plus a weight per character, for scanning seq from
        base and then the next signature; also returns the hits of seq's last one and the state."""
        restore(base)
        for st in states:
            st.moved = 0
        got = None
        for sg in seq:
            got = [scan(st, sg) for st in states]
        mine = snapshot()
        nhits = [scan(st, nxt.sig) for st in states] if nxt else None
        moved = sum(st.moved for st in states)
        return moved + CHAR_WEIGHT * len(states) * sum(len(x) for x in seq), got, mine, (nhits, snapshot())

    def improve(idx, d, seq, base, first=None):
        """A clearly cheaper signature for the target (scanner movement first, then length) than
        scanning seq (anchors and signature) from base, that leaves the next signature finding the same."""
        sig = seq[-1]
        if not args.follow or d.kind != 'func' or 'DO_NOT_HOOK' in d.name or \
                ('(' in sig and '*' not in sig) or re.search(r'[#@]', sig):
            return None
        nxt = defs[idx + 1] if idx + 1 < len(defs) else None
        cur, got, after, want = cost_of(seq, base, nxt)
        tgt = tgts[idx]
        if got != tgt or cur < IMPROVE_MIN_COST * len(states):
            restore(after)
            return None
        absolute = (d.first_in_file if first is None else first) and not args.chain_first
        noret = Sig.parse(sig).noret
        restore(base)
        cands = generate_backward(bins, states, tgt, noret, ('^',) if absolute else ('^', '.^'))
        restore(base)   # '~' would make the first one of a file depend on the file before
        cands += generate_follow(bins, states, tgt, ('', '^') if absolute else FOLLOW_MODES)
        for chain in ((False,) if absolute else (True, False)):
            restore(base)
            c = generate(bins, states, tgt, chain, noret)
            if c:
                cands.append(c)
            elif '|' in sig:
                # Every order of the alternatives: a failing one costs a scan to the end
                restore(base)
                cands += generate_split(bins, states, tgt, chain, noret, every=True)
        best = None
        for c in set(cands) - {sig}:
            cost, got, mine, nres = cost_of([c], base, nxt)
            if got != tgt or (mine != after and nres != want):
                continue
            if best is None or cost < best[0]:
                best = (cost, c, mine)
        if best and best[0] < cur * IMPROVE_RATIO:
            restore(best[2])
            return best[1]
        restore(after)
        return None

    forced, dropped = {}, set()
    pending_anchors, pending_snap = [], [None]   # anchors dropped right before the current definition

    def drop_anchors(idx):
        """Existing noHook anchors idx.. and the function after them: one '^' or '*' signature
        for that function from the state before the anchors, if clearly shorter."""
        j = idx
        while j + 1 < len(defs) and 'DO_NOT_HOOK' in defs[j + 1].name:
            j += 1
        x = j + 1
        if x >= len(defs) or not args.trust_current or defs[x].kind != 'func' or None in orig_hits[x]:
            return None
        if any(d.kind != 'func' or not d.nohook for d in defs[idx:x]):
            return None
        base = snapshot()
        tgts[x] = orig_hits[x]
        better = improve(x, defs[x], [defs[k].sig for k in range(idx, x + 1)], base, defs[idx].first_in_file)
        restore(base)
        return (j, better) if better else None

    for idx, d in enumerate(defs):
        snap = snaps[idx] = snapshot()
        pre_anchor = snap
        eff_sig[idx] = d.sig
        if idx in dropped:
            continue
        if idx in forced:
            c = forced.pop(idx)
            got = [scan(st, c) for st in states]
            assert got == orig_hits[idx], d.name
            tgts[idx] = seen_hits[id(d)] = got
            seen_notes[id(d)] = 'current'
            eff_sig[idx] = c
            changes[idx] = (d, sig_kind(c), d.sig, c, got, got)
            stats['changed_' + changes[idx][1]] += 1
            continue
        if d.sig.startswith('#'):
            got = [scan(st, d.sig) for st in states]
            want = vt_want.get(idx, orig_hits[idx])
            if Sig.parse(d.sig).pattern and got != want and None not in want:
                # A change before it moved the chain: a new signature for the same vtable
                restore(snap)
                decl = generate_var(bins, states, [h + b.vaddr for b, h in zip(bins, want)],
                                    chain_ok=not d.first_in_file or args.chain_first)
                restore(snap)
                new = '#' + decl.replace('|', '|#') if decl else None
                got = [scan(st, new) for st in states] if new else got
                if new and got == want:
                    changes[idx] = (d, 'vtable', d.sig, new, want, want)
                    eff_sig[idx] = new
                    stats['changed_vtable'] += 1
                else:
                    problems.append((d, 'VTABLE SIGNATURE LOST', got, want))
            tgts[idx] = seen_hits[id(d)] = got
            seen_notes[id(d)] = 'vtable'
            stats['vtable'] += 1
            continue
        if d.nohook and re.search(r'DO_NOT_HOOK|__STRUCT_OVERRIDE_ANCHOR', d.name) and not args.anchors:
            # noHook anchors are not kept: what follows gets a signature of its own
            if not pending_anchors:
                pending_snap[0] = snap
            pending_anchors.append(idx)
            removals.append(d)
            stats['anchors_removed'] += 1
            continue
        held, pending_anchors[:] = list(pending_anchors), []
        if 'DO_NOT_HOOK' in d.name and args.follow:
            res = drop_anchors(idx)
            if res:
                j, c = res
                removals.extend(defs[idx:j + 1])
                dropped.update(range(idx + 1, j + 1))
                forced[j + 1] = c
                stats['anchors_removed'] += j + 1 - idx
                continue
        cur = [scan(st, d.sig) for st in states]
        if 'DO_NOT_HOOK' in d.name and (None in cur or (fragile(d.sig) and 'anchor before' in d.decl)):
            # An anchor that no longer fits: drop it, what follows gets its own.
            restore(snap)
            removals.append(d)
            stats['anchors_removed'] += 1
            continue
        tgt, note = oracle.targets(d, cur)
        if args.trust_current and d.kind == 'func' and None not in orig_hits[idx]:
            tgt, note = orig_hits[idx], 'current'
        tgts[idx] = tgt
        seen_hits[id(d)] = list(cur)
        seen_notes[id(d)] = note
        if tgt is None and d.kind == 'var' and not d.decl.lstrip().startswith(('offsetVariable', 'instruction')):
            fixed = fix_variable(d, idx, cur)
            if fixed:
                continue
        if tgt is None:
            stats[note.split(':')[0]] += 1
            if d.kind != 'func' and all(c is not None for c in cur):
                var_report.append((d, [variable_value(b, d, c) for b, c in zip(bins, cur)],
                                   [variable_value(b, d, c) if c is not None else None for b, c in zip(bins, orig_hits[idx])]))
            if d.kind == 'var' and cur != orig_hits[idx]:
                var_changes.append((d, orig_hits[idx], cur))
            if any(c is None for c in cur):
                problems.append((d, f'FAILS TO MATCH ({note[:160]})', cur, None))
            elif note.startswith('ambiguous'):
                problems.append((d, note, cur, None))
            continue
        correct = cur == tgt
        stats['correct' if correct else 'wrong'] += 1
        if d.name in args.explain:
            print(f'\n--- explain {d.name}: "{d.sig}"  ({note})')
            for b, (l, _), t in zip(bins, snap, tgt):
                print(f'  {b.name:18} start {b.describe(l)}')
                print(f'  {"":18} want  {b.describe(t)}  bytes {b.code[t:t + 24].hex()}  [{b.compiler}]')
            pat = masked_bytes(bins, tgt, 32)
            print('  common:', ''.join('??' if x is None else f'{x:02x}' for x in pat))
        s0 = Sig.parse(d.sig)
        want_chain = not d.first_in_file or args.chain_first
        reason = None
        if not correct or fragile(d.sig):
            reason = 'wrong'
            if correct:
                stats['fragile'] += 1
        elif d.first_in_file and not args.chain_first and (s0.keep or s0.chain and re.search(r'[\^*]', d.sig)):
            reason = 'wrong'  # the first signature of a file stays absolute
        elif s0.alternative and want_chain:
            reason = 'alternative'
        elif not s0.chain and want_chain:
            reason = 'unchained'
        elif args.shorten and s0.chain:
            reason = 'shorten'
        if not reason:
            better = improve(idx, d, [d.sig], snap)
            if better:
                changes[idx] = (d, sig_kind(better), d.sig, better, cur, tgt)
                eff_sig[idx] = better
                stats['changed_' + changes[idx][1]] += 1
            continue

        new = None
        prev_fix = None
        anchor = None
        # The first signature of a file stays absolute when possible; chaining across the
        # file boundary (deterministic, files load sorted) is the fallback.
        for first in ([True, False] if d.first_in_file and not args.chain_first else [False]):
            if new is not None:
                break
            if first is False and d.first_in_file and reason != 'wrong':
                break
            if (want_chain and not first) or (reason == 'wrong' and not first):
                restore(snap)
                new = generate(bins, states, tgt, True, s0.noret)
                # A previous function that ends in a tail call (no ret) makes the scanner
                # skip past this one; '!' on it keeps the chain start right after its match.
                p = idx - 1
                if new is None and p >= 0 and defs[p].kind == 'func' and tgts.get(p) \
                        and all(a < b for a, b in zip(tgts[p], tgt)):
                    restore(snaps[p])
                    if Sig.parse(eff_sig[p]).noret:
                        # Already '!', but so long that it runs into this function: shortest '!' instead.
                        psig = generate(bins, states, tgts[p], Sig.parse(eff_sig[p]).chain, True)
                        restore(snaps[p])
                    else:
                        psig = '!' + eff_sig[p]
                    if psig and psig != eff_sig[p] and [scan(st, psig) for st in states] == tgts[p]:
                        new = generate(bins, states, tgt, True, s0.noret)
                        if new:
                            prev_fix = psig
                    if not prev_fix:
                        restore(snap)
            if (new is None or sig_len(new) > LONG_SIG) and reason == 'wrong' and not first and args.anchors:
                restore(snap)
                res = generate_anchor(bins, states, tgt, s0.noret)
                if res and new is not None and \
                        sum(sig_len(a) + 4 for a, _ in res[0]) + sig_len(res[1]) >= sig_len(new):
                    res = None
                if res:
                    chain, main = res
                    pre_anchor = snap
                    restore(snap)
                    for asig, _ in chain:
                        [scan(st, asig) for st in states]
                    new = main
                    anchor = chain
                    snap = snaps[idx] = snapshot()
            if new is None and reason == 'wrong':
                restore(snap)
                new = generate(bins, states, tgt, False, s0.noret)
            if new is None and reason == 'wrong':
                restore(snap)
                new = generate_split(bins, states, tgt, not first, s0.noret) \
                    or generate_split(bins, states, tgt, False, s0.noret)
                if new:
                    stats['backup_sigs'] += 1
            if new is None and reason == 'wrong' and args.anchors:
                restore(snap)
                res = generate_absolute_anchor(bins, states, tgt, s0.noret)
                if res:
                    chain, new = res
                    pre_anchor = snap
                    restore(snap)
                    for asig, _ in chain:
                        [scan(st, asig) for st in states]
                    anchor = chain
                    snap = snaps[idx] = snapshot()
                    stats['absolute_anchor'] += 1
            if new is None and reason == 'wrong' and not args.anchors:
                # Without anchors: backwards ('^', '.^') or through a call ('*'), the cheapest that finds it
                best = None
                for c in step_options(bins, states, tgt, first, True):
                    restore(snap)
                    m0 = sum(st.moved for st in states)
                    if [scan(st, c) for st in states] == tgt:
                        cost = sum(st.moved for st in states) - m0 + CHAR_WEIGHT * len(states) * len(c)
                        if best is None or cost < best[0]:
                            best = (cost, c)
                if best:
                    new = best[1]
                    stats['no_anchor_fallback'] += 1
            if new is None and reason == 'wrong':
                restore(snap)
                new = generate(bins, states, tgt, False, s0.noret, maxlen=LONG_ABSOLUTE)
                if new:
                    stats['long_absolute'] += 1
        if new and reason != 'wrong' and not prev_fix and sig_len(new) >= sig_len(d.sig) \
                and not (reason in ('unchained', 'alternative') and sig_len(new) == sig_len(d.sig)):
            new = None
        if prev_fix:
            p = idx - 1
            old = changes.get(p)
            changes[p] = (defs[p], (old[1] + '+' if old else '') + 'noret', defs[p].sig, prev_fix,
                          old[4] if old else tgts[p], tgts[p])
            eff_sig[p] = prev_fix
            stats['changed_noret_prev'] += 1
            snap = snaps[idx] = snapshot()
        restore(snap)
        final = new or d.sig
        got = [scan(st, final) for st in states]
        if got != tgt and held:
            # Nothing finds it without them: the anchors before it stay
            restore(pending_snap[0])
            for k in held:
                [scan(st, defs[k].sig) for st in states]
            snap = snaps[idx] = snapshot()
            if [scan(st, d.sig) for st in states] == tgt:
                for k in held:
                    removals.remove(defs[k])
                stats['anchors_removed'] -= len(held)
                stats['anchors_kept'] += len(held)
                new, got = None, tgt
                changes.pop(idx, None)
            else:
                restore(snap)
                got = [scan(st, final) for st in states]
        if got != tgt:
            problems.append((d, 'NO SIGNATURE FOUND (needs a noHook anchor or alternative)' if reason == 'wrong' else 'internal', got, tgt))
            for st, t in zip(states, tgt):
                st.last_start = t
                r = st.b.seek_ret(t)
                st.last = r if r >= 0 else t + 1
        if got == tgt and not (anchor and prev_fix):
            better = improve(idx, d, [a for a, _ in anchor or []] + [final], pre_anchor if anchor else snap)
            if better:
                if anchor:
                    stats['anchors_avoided'] += len(anchor)
                    snaps[idx] = pre_anchor
                anchor = None
                new = better
                reason = sig_kind(better)
        for asig, apos in anchor or []:
            anchors.append((d, asig, apos[oracle.ref_idx] + bins[oracle.ref_idx].vaddr))
            stats['anchors_added'] += 1
        if new and len(new) > MAX_SIG_CHARS:
            problems.append((d, f'signature longer than {MAX_SIG_CHARS} characters', got, tgt))
            new = None
        if new and new != d.sig:
            changes[idx] = (d, reason, d.sig, new, cur, tgt)
            eff_sig[idx] = new
            stats['changed_' + reason] += 1
    changes = [changes[k] for k in sorted(changes)]

    # Missing functions: absent (inlined or removed) in some builds. Not fixed here;
    # they need rewriting by hand, possibly together with their callers.
    if args.missing_list:
        write_missing_list(args.missing_list, bins, oracle, defs, seen_hits, seen_notes)

    # Report
    print('\nSTATS', dict(stats))
    print(f'\n=== {len(problems)} PROBLEMS')
    for d, why, got, tgt in problems:
        print(f'\n  {d.name}  [{d.file.name if d.file else "?"}:{(d.line or 0) + 1}]  "{d.sig}"')
        print(f'    {why}')
        for b, g in zip(bins, got):
            print(f'    {b.name}: got {b.describe(g)}')
        if tgt:
            for b, t in zip(bins, tgt):
                print(f'    {b.name}: want {b.describe(t)}')
    print(f'\n=== {len(changes)} CHANGES')
    for d, reason, old, new, cur, tgt in changes:
        where = f'{d.file.name}:{d.line + 1}' if d.file else '?'
        extra = ''
        if reason == 'wrong':
            extra = ' | was ' + ' / '.join(b.describe(c) for b, c in zip(bins, cur))
        print(f'  [{reason}] {d.name} ({where}): "{old}" -> "{new}"{extra}')
    if var_changes:
        print(f'\n=== {len(var_changes)} VARIABLE / NOOP / NOHOOK MATCHES THAT MOVED')
        for d, o, n in var_changes:
            print(f'  {d.name}: ' + ' / '.join(f'{b.describe(a)} -> {b.describe(c)}' for b, a, c in zip(bins, o, n)))

    print(f'\n=== {len(anchors)} NOHOOK ANCHORS ADDED')
    for d, asig, addr in anchors:
        print(f'  before {d.name}: "{asig}" at 0x{addr:x}')
    print(f'\n=== VARIABLES / NOOPS ({len(var_report)})')
    for d, vals, before in var_report:
        flag = '' if all(var_name_ok(d.name, v) for v in vals) else '   <-- NAME MISMATCH'
        flag += '' if vals == before else '   (CHANGED by this run; was ' + ' / '.join(map(str, before)) + ')'
        print(f'  {d.name}: ' + ' / '.join(map(str, vals)) + flag)

    if args.write:
        write_changes(changes, anchors, bits, removals, var_inserts, defs)
    return problems, changes


# --------------------------------------------------------------------------- reordering

def sig_kind(sig):
    return 'follow' if '*' in sig else 'backward' if '^' in sig else 'faster'


def seq_cost(states, seq):
    """Scanner movement over all binaries plus the character weight, scanning seq from the state."""
    for st in states:
        st.moved = 0
    got = [[scan(st, sg) for st in states] for sg in seq]
    return sum(st.moved for st in states) + CHAR_WEIGHT * len(states) * sum(len(x) for x in seq), got


def segments(defs):
    """Runs of adjacent function blocks in one .zhl file (only comment lines between them):
    their order in the file may change. Returns lists of definition indices."""
    out, cur = [], []
    lines_of = {}
    for i, d in enumerate(defs):
        ok = d.kind == 'func' and d.file is not None and d.decl_line is not None \
            and ('(' not in d.sig or '*' in d.sig) and not re.search(r'[#@]', d.sig)
        if ok and cur:
            p = defs[cur[-1]]
            if p.file != d.file:
                ok_join = False
            else:
                if d.file not in lines_of:
                    lines_of[d.file] = d.file.read_text().split('\n')
                between = lines_of[d.file][p.decl_line + 1:d.line]
                ok_join = all(l.strip().startswith('//') for l in between)
            if not ok_join:
                out.append(cur)
                cur = []
        if ok:
            cur.append(i)
        else:
            if cur:
                out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [s for s in out if len(s) >= 3]


def step_options(bins, states, tgt, absolute, fallback):
    """Signatures that find tgt from the current state: chained ones, and with fallback the rest."""
    opts = []
    if not absolute:
        s = generate(bins, states, tgt, True, False)
        if s:
            opts.append(s)
        opts += generate_backward(bins, states, tgt, False, ('.^',))
    if fallback or absolute:
        opts += generate_backward(bins, states, tgt, False, ('^',))
        s = generate(bins, states, tgt, False, False)
        if s:
            opts.append(s)
        opts += generate_follow(bins, states, tgt, ('', '^') if absolute else FOLLOW_MODES)
        if not opts:
            # The builds have nothing in common here: one alternative per group of builds
            for chain in ((False,) if absolute else (True, False)):
                s = generate_split(bins, states, tgt, chain, False)
                if s:
                    opts.append(s)
    return [o for o in opts if len(o) <= MAX_SIG_CHARS]


def plan_segment(bins, states, units, targets, absolute_first, last_fixed, window=4):
    """Greedy order of units (indices) and their signatures from the current state: each step
    takes the cheapest next function, chaining forward ('.') or back ('.^')."""
    snap = lambda: [(st.last, st.last_start) for st in states]

    def restore(s):
        for st, (l, ls) in zip(states, s):
            st.last, st.last_start = l, ls

    ref = len(bins) - 1
    todo = [u for u in units if u != last_fixed]
    order, cur_addr = [], None
    while todo or last_fixed is not None:
        if not todo:
            cands = [last_fixed]
            last_fixed = None
        elif cur_addr is None:
            # An absolute start is cheapest at either end of the code
            by_addr = sorted(todo, key=lambda u: targets[u][ref])
            cands = by_addr[:window] + by_addr[-window:]
        elif len(todo) <= 2 * window:
            cands = list(todo)
        else:
            by_dist = sorted(todo, key=lambda u: abs(targets[u][ref] - cur_addr))
            cands = by_dist[:2 * window] + [min(todo, key=lambda u: targets[u][ref])]
        absolute = absolute_first and not order
        base = snap()
        best = None
        for fallback in (False, True):
            if fallback and cur_addr is not None:
                cands = sorted(cands, key=lambda u: abs(targets[u][ref] - cur_addr))[:3]
            for u in dict.fromkeys(cands):
                restore(base)
                for s in step_options(bins, states, list(targets[u]), absolute, fallback):
                    restore(base)
                    cost, got = seq_cost(states, [s])
                    if got[0] != list(targets[u]):
                        continue
                    key = (cost, abs(targets[u][ref] - cur_addr) if cur_addr is not None else 0)
                    if best is None or key < best[0]:
                        best = (key, u, s)
            if best:
                break
        restore(base)
        if not best:
            if os.environ.get('ZHL_DEBUG_REORDER'):
                print('   no step from', [hex(x) for x in (cur_addr,) if x is not None], 'cands', [hex(targets[u][ref]) for u in cands])
            return None
        _, u, s = best
        if [scan(st, s) for st in states] != list(targets[u]):
            return None
        order.append((u, s))
        if u in todo:
            todo.remove(u)
        cur_addr = targets[u][ref]
    return order


REORDER_MIN_COST = 8192   # per function and binary: runs cheaper than this stay as they are


def reorder(args):
    if not args.no_regen:
        regenerate(args.platform)
    defs, _, _, bits = load_definitions(args.platform)
    bins = [Binary(p, bits) for p in args.binaries]
    states = [ScanState(b) for b in bins]
    before, after, hits = [], [], []
    for d in defs:
        before.append([(st.last, st.last_start) for st in states])
        hits.append([scan(st, d.sig) for st in states])
        after.append([(st.last, st.last_start) for st in states])

    def restore(s):
        for st, (l, ls) in zip(states, s):
            st.last, st.last_start = l, ls

    def state_free(d):
        """A signature whose match and resulting state do not depend on the state before it."""
        s = Sig.parse(d.sig)
        return not s.chain and not s.keep and bool(s.pattern) and '#' not in d.sig

    stats = defaultdict(int)

    def plan_one(seg):
        """(plan, old cost, new cost, anchors) for seg from the current state, or None."""
        units = [i for i in seg if 'DO_NOT_HOOK' not in defs[i].name]
        anchors = [i for i in seg if i not in units]
        if len(units) < 3 or any(None in hits[i] for i in units) or (anchors and seg[-1] in anchors):
            return None
        nxt = seg[-1] + 1
        last_fixed = None if nxt >= len(defs) or state_free(defs[nxt]) else seg[-1]
        base = [(st.last, st.last_start) for st in states]
        old_cost, got = seq_cost(states, [defs[i].sig for i in seg])
        restore(base)
        if got != [hits[i] for i in seg] or old_cost < REORDER_MIN_COST * len(bins) * len(seg):
            return None
        plan = plan_segment(bins, states, units, {i: hits[i] for i in units}, defs[seg[0]].first_in_file, last_fixed)
        restore(base)
        if not plan:
            stats['no_plan'] += 1
            return None
        new_cost, got = seq_cost(states, [s for _, s in plan])
        ok = all(g == hits[u] for g, (u, _) in zip(got, plan))
        if ok and last_fixed is not None:
            ok = [(st.last, st.last_start) for st in states] == after[seg[-1]]
        restore(base)
        stats['segments'] += 1
        if not ok:
            stats['state_differs'] += 1
            return None
        if new_cost > old_cost * IMPROVE_RATIO:
            return None
        return plan, old_cost, new_cost, anchors

    plans = []
    only = os.environ.get('ZHL_REORDER_ONLY')
    seg_at = {seg[0]: seg for seg in segments(defs)}
    snap = lambda: [(st.last, st.last_start) for st in states]

    def tail_ok(k):
        """The definitions from k on find what they found before, until the chain state is the
        original one again."""
        for j in range(k, min(len(defs), k + 400)):
            if snap() == before[j]:
                return True
            if [scan(st, defs[j].sig) for st in states] != hits[j]:
                return False
        return k + 400 >= len(defs)

    restore([(0, 0)] * len(bins))
    i = 0
    while i < len(defs):
        seg = seg_at.get(i)
        planned = None
        if seg and not (only and defs[i].file.name != only):
            planned = plan_one(seg)
        if planned:
            plan, old_cost, new_cost, anchors = planned
            start = snap()
            [[scan(st, s) for st in states] for _, s in plan]
            end = snap()
            if tail_ok(seg[-1] + 1):
                restore(end)
                moved = [u for u, _ in plan] != [u for u in seg if u not in anchors]
                stats['reordered' if moved else 'resigned'] += 1
                stats['saved'] += old_cost - new_cost
                stats['anchors_removed'] += len(anchors)
                plans.append((seg, plan, old_cost, new_cost))
                if args.explain_reorder:
                    print(f'\n{defs[seg[0]].file.name}: cost {old_cost} -> {new_cost}')
                    for u, s in plan:
                        print(f'  {bins[-1].vaddr + hits[u][-1]:08x} "{s}"  {defs[u].name}')
                i = seg[-1] + 1
                continue
            stats['tail_differs'] += 1
            restore(start)
        got = [scan(st, defs[i].sig) for st in states]
        if got != hits[i]:
            sys.exit(f'internal: {defs[i].name} moved')
        i += 1

    print('\nREORDER', dict(stats))
    if args.write:
        write_reorder(defs, plans)


def write_reorder(defs, plans):
    by_file = defaultdict(list)
    for seg, plan, _, _ in plans:
        by_file[defs[seg[0]].file].append((seg, plan))
    for f, items in by_file.items():
        lines = f.read_text().split('\n')
        for seg, plan in sorted(items, key=lambda x: -defs[x[0][0]].line):
            first, last = defs[seg[0]], defs[seg[-1]]
            start = first.line   # comments above the run stay where they are
            blocks = {}
            prev_end = start - 1
            for i in seg:
                d = defs[i]
                lead = lines[prev_end + 1:d.line] if i != seg[0] else lines[start:d.line]
                blocks[i] = (lead, lines[d.line:d.decl_line + 1])
                prev_end = d.decl_line
            out = []
            for u, s in plan:
                lead, body = blocks[u]
                m = ZHL_SIG.match(body[0])
                rest = re.sub(r'//\s*(non-)*unique sig', '// non-unique sig' if re.search(r'[.^]', s) else '// unique sig', m.group(3))
                out += lead + [f'{m.group(1)}"{unesc(s)}":{rest}'] + body[1:]
            lines[start:last.decl_line + 1] = out
        f.write_text('\n'.join(lines))
    print(f'\nreordered {len(plans)} segments in {len(by_file)} files')


VTABLE_PREFIX = 'VTableSig_'


def vtables(args):
    """Functions in a vtable get no signature of their own: one '#' signature per class finds
    the vtable (where its constructor stores it), the functions after it take its slots."""
    if not args.no_regen:
        regenerate(args.platform)
    defs, _, _, bits = load_definitions(args.platform)
    bins = [Binary(p, bits) for p in args.binaries]
    states = [ScanState(b) for b in bins]
    snap = lambda: [(st.last, st.last_start) for st in states]

    def restore(s):
        for st, (l, ls) in zip(states, s):
            st.last, st.last_start = l, ls
    before, hits = [], []
    for d in defs:
        before.append(snap())
        hits.append([scan(st, d.sig) for st in states])

    with_syms = [b for b in bins if b.vtables()]
    for x, b in enumerate(bins):
        if not b.vtables() and with_syms:
            r = bins.index(with_syms[-1])
            b.find_vtables(bins[r], {h[r]: h[x] for h in hits if h[r] is not None and h[x] is not None})
    # (offset per binary) -> [(class, slot)] where every build has that function in that slot
    common = set.intersection(*[set(b.vtables()) for b in bins])
    slot_of = defaultdict(list)
    for cls in sorted(common):
        tabs = [b.vtables()[cls][1] for b in bins]
        for k in range(min(map(len, tabs))):
            slot_of[tuple(t[k] for t in tabs)].append((cls, k))

    ranges = []   # (first, end) of each file's definitions
    for i, d in enumerate(defs):
        if ranges and (d.file is None or d.file == defs[ranges[-1][0]].file):
            ranges[-1][1] = i + 1
        else:
            ranges.append([i, i + 1])

    def state_free(sig):
        s = Sig.parse(sig)
        return not s.chain and not s.keep and bool(s.pattern) and '#' not in sig
    weight = CHAR_WEIGHT * len(bins)

    def step(sig):
        m0 = sum(st.moved for st in states)
        got = [scan(st, sig) for st in states]
        return got, sum(st.moved for st in states) - m0 + weight * len(sig)

    def movable(i):
        d = defs[i]
        nxt = defs[i + 1] if i + 1 < len(defs) else None
        return d.kind == 'func' and 'DO_NOT_HOOK' not in d.name and not d.nohook and d.decl_line is not None \
            and None not in hits[i] and not re.search(r'\b(virtual|redirect)\b', d.decl) \
            and ('(' not in d.sig or '*' in d.sig) and not re.search(r'[#@]', d.sig) \
            and not (nxt and nxt.sig == '') and tuple(hits[i]) in slot_of

    def build(a, b, groups, start):
        """The file's signatures from start with the grouped functions moved to vtable blocks:
        (plan [(index, signature or None to drop)], vtable blocks, cost) or None."""
        restore(start)
        moved = {i for g in groups.values() for _, i in g}
        plan, cost, first = [], 0, not args.chain_first
        for i in range(a, b):
            if i in moved:
                continue
            d = defs[i]
            base = snap()
            got, c = step(d.sig)
            if got == hits[i] and not (first and d.kind == 'func' and not state_free(d.sig)):
                plan.append((i, d.sig))
                cost += c
                first = False
                continue
            restore(base)
            if 'DO_NOT_HOOK' in d.name:
                plan.append((i, None))
                continue
            if d.kind != 'func' or ('(' in d.sig and '*' not in d.sig) or re.search(r'[#@]', d.sig):
                return None
            best = None
            for sg in step_options(bins, states, list(hits[i]), first, True):
                restore(base)
                got, c = step(sg)
                if got == hits[i] and (best is None or c < best[0]):
                    best = (c, sg)
            restore(base)
            if not best:
                return None
            step(best[1])
            plan.append((i, best[1]))
            cost += best[0]
            first = False
        blocks = []
        for cls, g in sorted(groups.items()):
            vas = [bb.vtables()[cls][0] for bb in bins]
            for k, i in g:
                if [bb.vtables()[cls][1][k] for bb in bins] != hits[i]:
                    return None
            j = vtable_var(a, b, vas)
            if j is not None:
                blocks.append((cls, j, sorted(g)))
                continue
            decl = generate_var(bins, states, vas, chain_ok=not first)
            if not decl:
                return None
            vsig = '#' + decl.replace('|', '|#')
            got, c = step(vsig)
            if None in got or [st.vt for st in states] != vas:
                return None
            cost += c + weight * 4 * sum(1 for x, y in zip(g, g[1:]) if y[0] != x[0] + 1)
            blocks.append((cls, decl, sorted(g)))
            first = False
        return plan, blocks, cost

    def vtable_var(a, b, vas):
        """An existing 'void** NAME;' of the file whose single capture holds this vtable: it becomes
        'vtable NAME;' instead of a second declaration."""
        for j in range(a, b):
            d = defs[j]
            if d.kind != 'var' or not d.sig or d.sig.startswith('#') or None in hits[j] or \
                    not re.match(r'\s*void\s*\*\s*\*\s*\w+\s*;', d.decl):
                continue
            s = Sig.parse(d.sig)
            if s.alternative or len(s.caps) != 1 or s.caps[0][1] != 4 or \
                    (j + 1 < b and defs[j + 1].kind == 'var' and not defs[j + 1].sig):
                continue
            if [struct.unpack_from('<I', bb.code, h - s.start + s.caps[0][0])[0] for bb, h in zip(bins, hits[j])] == vas:
                return j
        return None

    def tail_ok(k):
        for j in range(k, min(len(defs), k + 400)):
            if snap() == before[j]:
                return True
            if [scan(st, defs[j].sig) for st in states] != hits[j]:
                return False
        return k + 400 >= len(defs)

    stats = defaultdict(int)
    plans = []
    restore([(0, 0)] * len(bins))
    for a, b in ranges:
        start = snap()
        f = defs[a].file
        units = [i for i in range(a, b) if movable(i)]
        skip = f is None or any(d.sig.startswith('#') for d in defs[a:b]) or \
            any(l.lstrip().startswith('#if') for l in f.read_text().split('\n'))
        accepted = None
        if units and not skip:
            restore(start)
            for st in states:
                st.moved = 0
            old = sum(step(defs[i].sig)[1] for i in range(a, b))
            # Each function in its own class's vtable if it is there, else the one most share
            count = defaultdict(int)
            for i in units:
                for cls, _ in slot_of[tuple(hits[i])]:
                    count[cls] += 1
            groups = defaultdict(list)
            for i in units:
                opts = slot_of[tuple(hits[i])]
                own = [o for o in opts if o[0] == defs[i].name.split('::')[0]]
                cls, k = own[0] if own else max(opts, key=lambda o: (count[o[0]], o[0]))
                groups[cls].append((k, i))
            cur, take = old, {}
            for cls in sorted(groups, key=lambda c: -len(groups[c])):
                trial = dict(take, **{cls: groups[cls]})
                res = build(a, b, trial, start)
                # Without noHook anchors a vtable is often the only stable way: any gain counts
                ratio = 1.0 if any('DO_NOT_HOOK' in defs[i].name for i in range(a, b)) else IMPROVE_RATIO
                if res and res[2] < cur * ratio:
                    cur, take, accepted = res[2], trial, res
        if accepted:
            restore(start)
            build(a, b, take, start)
            end = snap()
            if tail_ok(b):
                restore(end)
                plans.append((a, b) + accepted[:2] + (old, cur))
                stats['files'] += 1
                stats['functions'] += sum(len(g) for _, _, g in accepted[1])
                stats['vtables'] += len(accepted[1])
                stats['saved'] += old - cur
                if args.explain_reorder:
                    print(f'\n{f.name}: cost {old} -> {cur}')
                    for cls, decl, g in accepted[1]:
                        decl = defs[decl].name if isinstance(decl, int) else decl
                        print(f'  "{decl}"  vtable {cls}: ' + ' '.join(f'{k}:{defs[i].name.split("::")[-1]}' for k, i in g))
                continue
            stats['tail_differs'] += 1
        restore(start)
        for i in range(a, b):
            if [scan(st, defs[i].sig) for st in states] != hits[i]:
                sys.exit(f'internal: {defs[i].name} moved')
    print('\nVTABLES', dict(stats))
    if args.write:
        write_vtables(defs, plans)


STRUCT_START = re.compile(r'^\s*struct\b')
STRUCT_END = re.compile(r'^\s*\}\}\s*;?\s*$')


def struct_tail(lines):
    """Index of the first line of the struct blocks at the end of a file (len(lines) if none)."""
    i = len(lines)
    while True:
        k = i
        while k > 0 and (not lines[k - 1].strip() or lines[k - 1].lstrip().startswith('//')):
            k -= 1
        if k == 0 or not STRUCT_END.match(lines[k - 1]):
            return i
        s = k - 1
        while s > 0 and not STRUCT_START.match(lines[s]):
            s -= 1
        if not STRUCT_START.match(lines[s]):
            return i
        i = s


def slot_lines(defs, g, take):
    out, nxt = [], 0
    for k, i in g:
        if k != nxt:
            out.append(f'[{k}]:')
        out += take[i]
        nxt = k + 1
    return out


def write_vtables(defs, plans):
    for a, b, plan, blocks, _, _ in plans:
        f = defs[a].file
        lines = f.read_text().split('\n')
        edits, take = [], {}   # (lo, hi, replacement)
        for cls, decl, g in blocks:
            for k, i in g:
                d = defs[i]
                lo = d.line
                while i != a and lo > 0 and lines[lo - 1].strip().startswith('//'):
                    lo -= 1
                take[i] = [l for l in lines[lo:d.line] + lines[d.line + 1:d.decl_line + 1]]
                edits.append((lo, d.decl_line + 1, []))
        for i, sg in plan:
            d = defs[i]
            if sg is None:
                edits.append((d.line, d.decl_line + 1, []))
            elif sg != d.sig:
                m = ZHL_SIG.match(lines[d.line])
                rest = re.sub(r'//\s*(non-)*unique sig', '// non-unique sig' if re.search(r'[.^~]', sg) else '// unique sig', m.group(3))
                lines[d.line] = f'{m.group(1)}"{unesc(sg)}":{rest}'
        new_blocks = []
        for cls, decl, g in blocks:
            if isinstance(decl, int):
                d = defs[decl]
                line = re.sub(r'void\s*\*\s*\*\s*(\w+)\s*;', r'vtable \1;', lines[d.decl_line], 1)
                edits.append((d.decl_line, d.decl_line + 1, [line] + slot_lines(defs, g, take)))
            else:
                name = VTABLE_PREFIX + re.sub(r'\W', '_', cls)
                new_blocks += [f'"{unesc(decl)}":', f'vtable {name};'] + slot_lines(defs, g, take) + ['']
        for lo, hi, rep in sorted(edits, key=lambda e: e[0], reverse=True):
            lines[lo:hi] = rep
        while lines and not lines[-1].strip():
            lines.pop()
        if new_blocks:
            # Before the struct blocks at the end of the file (structs have no signature)
            at = struct_tail(lines)
            if at == len(lines):
                lines += [''] + new_blocks[:-1]
            else:
                lines[at:at] = new_blocks
        f.write_text('\n'.join(lines) + '\n')
    print(f'\nvtables in {len(plans)} files')


def hyperspace_usage(name):
    """Files under src/ (zhl and generated code excluded) that hook or call name."""
    if '::' in name:
        cls, meth = name.rsplit('::', 1)
        pats = [rf'HOOK_\w*\(\s*{re.escape(cls)}\s*,\s*{re.escape(meth)}\b',
                rf'(->|\.|::){re.escape(meth)}\s*\(']
        if re.fullmatch(r'destructor\d*|constructor\d*', meth):
            pats = [pats[0]]
    else:
        pats = [rf'\b{re.escape(name)}\s*\(']
    out = {}
    src = os.path.join(ROOT, 'src')
    for dp, _, fs in os.walk(src):
        if '/zhl' in dp or 'generated' in dp:
            continue
        for f in fs:
            if not f.endswith(('.cpp', '.h')):
                continue
            text = open(os.path.join(dp, f), errors='replace').read()
            for kind, pat in zip(('hook', 'call'), pats):
                if re.search(pat, text):
                    out.setdefault(kind, []).append(os.path.relpath(os.path.join(dp, f), ROOT))
    return out


def write_missing_list(path, bins, oracle, defs, seen_hits, seen_notes=None):
    rows = []
    for d in defs:
        if d.kind != 'func' or re.search(r'DO_NOT_HOOK|__STRUCT_OVERRIDE_ANCHOR', d.name):
            continue
        if re.search(r'\D\d+$', d.name):
            continue   # Name1, Name2: duplicates of a function; where a build has one copy they bind to it
        note = (seen_notes or {}).get(id(d), '')
        if note.startswith('missing: the intended piece'):
            r = oracle.ref_idx
            off = oracle.intent[id(d)]
            piece = bins[r].describe(off).split(' = ', 1)[-1]
            per = oracle.intent_per_bin(d)
            missing = [i for i, x in enumerate(per) if x == 'missing']
            is_clone = any(cmp.CLONE_SUFFIX_RE.search(f) for _, f in bins[r].addr_syms[off])
            kind = 'inlined or removed'
            if is_clone:
                kind = f'split off ({piece}) in the other builds'
            elif any(bins[i].short.get(re.sub(r'\(.*', '', piece)) for i in missing):
                kind = f'only other overloads exist here; the original set binds {piece}'
            hits = seen_hits.get(id(d))
            bound = [f'{bins[i].name}: ' + (bins[i].describe(hits[i]) if hits and hits[i] is not None else 'no match')
                     for i in missing]
            rows.append((d, [bins[i].name for i in missing], kind, bound, hyperspace_usage(d.name)))
            continue
        if oracle.from_intent(d) not in (None, 'missing') or oracle.from_comment(d):
            continue
        if re.search(r'//\s*[0-9a-fA-F]{6,}', d.decl) and (seen_notes or {}).get(id(d), '').startswith(('missing', 'not in')):
            r = oracle.ref_idx
            hits = seen_hits.get(id(d)) or [None] * len(bins)
            ref_off = int(re.search(r'//\s*([0-9a-fA-F]{6,})', d.decl).group(1), 16) - bins[r].vaddr
            keys = {clone_key(m) for m, _ in bins[r].addr_syms.get(ref_off, ())}
            missing = [i for i, b in enumerate(bins) if not any(b.keyed.get(k) for k in keys)]
            if missing and len(missing) < len(bins):
                bound = [f'{bins[i].name}: ' + (bins[i].describe(hits[i]) if hits[i] is not None else 'no match')
                         for i in missing]
                rows.append((d, [bins[i].name for i in missing], 'inlined or removed', bound, hyperspace_usage(d.name)))
            continue
        per_bin = [oracle.candidates(b, d) or oracle.intentional_candidates(b, d) for b in bins]
        missing = [i for i, c in enumerate(per_bin) if not c]
        hits = seen_hits.get(id(d))
        numbered = re.match(r'(.*\D)\d+$', d.name)
        if len(missing) == len(bins) and numbered and hits:
            # A numbered GCC clone (Name2 = Name .part/.constprop): missing where no build
            # of that compiler has the piece, or where its signature finds nothing.
            missing = [i for i, h in enumerate(hits) if h is None or
                       not any(cmp.CLONE_SUFFIX_RE.search(full) for _, full in bins[i].addr_syms.get(h, ()))]
            if not missing or len(missing) == len(bins):
                continue
            ref = next(i for i in range(len(bins)) if i not in missing)
            kind = 'numbered clone: ' + bins[ref].describe(hits[ref]).split(' = ', 1)[-1] + \
                   ' has no such piece here'
            bound = [f'{bins[i].name}: ' + (bins[i].describe(hits[i]) if hits[i] is not None else 'no match')
                     for i in missing]
            rows.append((d, [bins[i].name for i in missing], kind, bound, hyperspace_usage(d.name)))
            continue
        if not missing or len(missing) == len(bins) or oracle.from_comment(d):
            continue
        ref = next(i for i in range(len(bins)) if i not in missing)
        was_part = any('.part' in m for o in per_bin[ref] for m, _ in bins[ref].addr_syms[o])
        whole = any(bins[i].short.get(n) for i in missing for n in expected_short_names(d.name))
        if was_part and whole:
            kind = 'split (.part) elsewhere, one whole function here'
        elif whole:
            kind = 'only overloads/clones claimed by other definitions'
        else:
            kind = 'inlined or removed'
        bound = [f'{bins[i].name}: ' + (bins[i].describe(hits[i]) if hits and hits[i] is not None else 'no match')
                 for i in missing]
        rows.append((d, [bins[i].name for i in missing], kind, bound, hyperspace_usage(d.name)))
    with open(path, 'w') as f:
        f.write('# Functions missing in some Windows builds\n\n')
        f.write('No symbol of that name in the listed builds: inlined into every caller, removed, or '
                '(GCC partial inlining) split into a `.part` piece in some builds and whole in others. '
                'Their signatures cannot bind correctly there; if Hyperspace needs them they have to be '
                'rewritten by hand, sometimes together with the functions that call them.\n\n')
        f.write('| Function | zhl | Missing in | Kind | Signature currently binds to | Hyperspace hooks | Hyperspace calls |\n'
                '|---|---|---|---|---|---|---|\n')
        for d, missing, kind, bound, use in rows:
            f.write(f'| `{d.name}` | {d.file.name if d.file else "?"}:{(d.line or 0) + 1} | {", ".join(missing)} | {kind} | '
                    f'{"<br>".join(bound)} | {", ".join(use.get("hook", [])) or "-"} | '
                    f'{", ".join(use.get("call", [])) or "-"} |\n')
        # Code patches: they need someone to read the assembly of every build
        nops = [d for d in defs if d.kind == 'noop']
        bad = [(d, seen_hits.get(id(d))) for d in nops
               if not seen_hits.get(id(d)) or None in seen_hits[id(d)]]
        if bad:
            f.write('\n## NOP patches to redo by hand\n\n'
                    'NoOpDefinition overwrites the captured bytes with 0x90 at load. The patched code differs '
                    'between the builds, so these need someone to read the assembly of each build.\n\n'
                    '| Patch | zhl | Signature | Finds nothing in |\n|---|---|---|---|\n')
            for d, h in bad:
                where = [b.name for b, x in zip(bins, h or [None] * len(bins)) if x is None]
                f.write(f'| `{d.name}` | {d.file.name if d.file else "?"}:{(d.line or 0) + 1} | `{d.sig}` | {", ".join(where)} |\n')
    print(f'wrote {len(rows)} missing functions to {path}')


def write_changes(changes, anchors, bits, removals=(), var_inserts=(), defs=()):
    by_file = defaultdict(list)
    for d, new in var_inserts:
        # A follower of a multi-capture signature: its declaration line, after its head's.
        heads = [h for h in defs if h.file is not None and h.kind == 'var' and h.sig]
        for f in sorted({h.file for h in heads}):
            lines = f.read_text().split('\n')
            hit = [i for i, l in enumerate(lines) if re.search(rf'\b{re.escape(d.name)}\s*;', l)
                   and not ZHL_SIG.match(l)]
            if hit:
                by_file[f].append(('insert', hit[0], new))
                break
    for d in removals:
        by_file[d.file].append(('remove', d.line, d))
    def in_file(s):   # a vtable declaration's signature is written without the '#' the generator adds
        return s[1:].replace('|#', '|') if s.startswith('#') else s
    for d, reason, old, new, cur, tgt in changes:
        by_file[d.file].append(('sig', d.line, in_file(old), in_file(new)))
    for d, asig, addr in anchors:
        by_file[d.file].append(('anchor', d.line, d, asig, addr))
    cc = '__amd64 ' if bits == 64 else ''
    for f, items in by_file.items():
        lines = f.read_text().split('\n')
        # bottom-up so insertions do not shift pending line numbers
        items = [(it, n) for n, it in enumerate(items)]
        for item, _ in sorted(items, key=lambda x: (x[0][1], x[0][0] in ('sig', 'insert'), x[1]), reverse=True):
            if item[0] == 'sig':
                _, ln, old, new = item
                m = ZHL_SIG.match(lines[ln])
                assert m and m.group(2).replace('\\?', '?') == old.replace('\\?', '?'), (f, ln, lines[ln])
                rest = re.sub(r'//\s*(non-)*unique sig', '// non-unique sig' if re.search(r'[.^]', new) else '// unique sig', m.group(3))
                lines[ln] = f'{m.group(1)}"{unesc(new)}":{rest}'
            elif item[0] == 'insert':
                _, ln, new = item
                lines[ln:ln] = [f'"{unesc(new)}":  // ' + ('non-unique sig' if '.' in new else 'unique sig')]
            elif item[0] == 'remove':
                _, ln, d = item
                assert ZHL_SIG.match(lines[ln]).group(2) == d.sig, (f, ln)
                del lines[d.decl_line]
                del lines[ln]
            else:
                _, ln, d, asig, addr = item
                owner = '::'.join(d.name.split('::')[:-1])
                if owner:
                    name = f'{owner}::__DO_NOT_HOOK_{addr:x}'
                else:  # free function: a global name, unique per file
                    name = f'DO_NOT_HOOK_{re.sub(r"\W", "_", f.stem).upper()}_{addr:x}'
                lines[ln:ln] = [f'"{unesc(asig)}":  // non-unique sig',
                                f'noHook {cc}void {name}(); // {addr:08x} anchor before {d.name}']
        f.write_text('\n'.join(lines))
    print(f'\nwrote {len(changes)} signatures, {len(anchors)} new anchors, removed {len(removals)} anchors, in {len(by_file)} files')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--platform', default='ELF64', choices=PLATFORMS)
    ap.add_argument('binaries', nargs='+', help='oldest first; the last one matches the .zhl address comments')
    ap.add_argument('--write', action='store_true')
    ap.add_argument('--anchors', action='store_true', help='keep DO_NOT_HOOK noHook anchors and add new ones (default: remove them)')
    ap.add_argument('--comment-ref', type=int, default=-1, help='index of the binary the .zhl address comments refer to (default: last)')
    ap.add_argument('--intent-dir', help='original signature folder (e.g. win32/1.6.9) whose bindings on the --comment-ref binary define what each definition means')
    ap.add_argument('--missing-list', help='write a markdown list of functions missing in some builds')
    ap.add_argument('--explain', action='append', default=[], help='print scan state and bytes for this definition')
    ap.add_argument('--no-regen', action='store_true', help='do not run parsefuncs.sh first')
    ap.add_argument('--shorten', action='store_true', help='also shorten signatures that are already chained and correct')
    ap.add_argument('--chain-first', action='store_true', help='also chain the first signature of each file')
    ap.add_argument('--trust-current', action='store_true', help='the functions the signatures find now are the right ones (verified by verify_sigs.py)')
    ap.add_argument('--no-follow', dest='follow', action='store_false', help="do not replace long signatures, alternatives and anchors by '^' or '*' signatures")
    ap.add_argument('--reorder', action='store_true', help="reorder runs of functions in each .zhl file so that they chain up ('.') and down ('.^')")
    ap.add_argument('--vtables', action='store_true', help="find functions through their class's vtable ('#') where that is faster")
    ap.add_argument('--explain-reorder', action='store_true', help='print every reordered run and vtable')
    args = ap.parse_args()
    vtables(args) if args.vtables else reorder(args) if args.reorder else run(args)


if __name__ == '__main__':
    main()
