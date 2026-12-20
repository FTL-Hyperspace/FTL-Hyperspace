#!/usr/bin/env python3
"""Check that Windows signatures still bind when the .text segment was shifted by ASLR.

    check_reloc_sigs.py <zhl.log> <FTLGame.exe> <FTLGameWin32.cpp> [version - e.g. 1.6.13]

Windows only ever moved the exe in 64K steps, which changes byte 2 & 3 of every relocated
dword. The scan will run again using the preferred base with the SigScan model of
zhl_chain_opt.py and is then compared to zhl.log. A signature is marked as FRAGILE,
when a non-wildcarded byte of a signature get changed or as RISK when an alternative
location suddenly matches because of relocated bytes with the new base.
"""
import re
import sys

from preprocess import defines_for, preprocess
import zhl_chain_opt as zco

# Windows puts the .text segment at one of 256 possible 64K steps. Allow a little more room below the preferred base too
SHIFTS = range(-0x3f, 0x101)


def parse_log(path):
    """(name, address) of every function binding in scan order."""
    entries = []
    for line in open(path):
        m = re.match(r'Found address for (\S+): 0x([0-9a-f]+), dist -?\d+', line)
        if m:
            entries.append((m.group(1), int(m.group(2), 16)))
    return entries


def loose_regex(pattern, sentinel):
    """Candidates for a match at some base; relocated high bytes read as the sentinel."""
    parts = [b'.' if byte is None else b'[' + re.escape(bytes([byte])) + re.escape(bytes([sentinel])) + b']'
             for byte in pattern]
    return re.compile(b''.join(parts), re.DOTALL)


def matches_at(code, moving, pattern, pos, loose):
    dwords = set()
    for i, byte in enumerate(pattern):
        if byte is None:
            continue
        if loose and pos + i in moving:
            dwords.add(moving[pos + i])
        elif code[pos + i] != byte:
            return False
    if not dwords:
        return True
    shifts = set(SHIFTS)
    for dword in dwords:
        high = code[dword + 2] | code[dword + 3] << 8
        wanted = {}
        for j in (2, 3):
            i = dword + j - pos
            if 0 <= i < len(pattern) and pattern[i] is not None:
                wanted[j] = pattern[i]
        shifts = {k for k in shifts
                  if all(((high + k) & 0xffff) >> (8 * (j - 2)) & 0xff == v for j, v in wanted.items())}
        if not shifts:
            return False
    return True


class Image:
    def __init__(self, binary):
        self.code = binary.code
        # high bytes of each relocated dword -> offset of that dword
        self.moving = {}
        for rva in binary.relocs:
            self.moving[rva + 2] = rva
            self.moving[rva + 3] = rva
        counts = [0] * 256
        for byte in self.code:
            counts[byte] += 1
        self.sentinel = min(range(256), key=lambda b: counts[b])
        loose = bytearray(self.code)
        for pos in self.moving:
            if pos < len(loose):
                loose[pos] = self.sentinel
        self.loose_code = bytes(loose)

    def loose_hits(self, pattern, low, high):
        """Positions in [low, high] where the pattern matches at some base, lowest first."""
        if high < low:
            return
        expression = loose_regex(pattern, self.sentinel)
        pos = low
        while True:
            m = expression.search(self.loose_code, pos, high + len(pattern))
            if not m:
                return
            if matches_at(self.code, self.moving, pattern, m.start(), True):
                yield m.start()
            pos = m.start() + 1


def check(image, sig, window, hit):
    """Notes on one pattern search of the replay: hit is its match, None if it failed."""
    pattern, text = sig.pattern, sig.text.replace('\\?', '?')
    last = len(image.code) - len(pattern)
    direction, origin = window
    if hit is None:
        low, high = (0, origin) if direction == 'back' else (origin, last)
        found = next(image.loose_hits(pattern, low, high), None)
        return [f"alternative '{text}' tried before can match at another base, at {found:#x}"] if found is not None else []
    notes = []
    fragile = [i for i, byte in enumerate(pattern) if byte is not None and hit + i in image.moving]
    if fragile:
        notes.append(f"'{text}' has relocated bytes at +{fragile[0]}")
    if direction == 'back':
        found = max(image.loose_hits(pattern, hit + 1, origin), default=None)
    else:
        found = next(image.loose_hits(pattern, origin, hit - 1), None)
    if found is not None:
        notes.append(f"'{text}' can match {found - hit:+d} from the binding")
    return notes


def main():
    log_path, exe_path, cpp_path = sys.argv[1:4]
    version = sys.argv[4] if len(sys.argv) > 4 else '1.6.13'
    binary = zco.Binary(exe_path, 32)
    image = Image(binary)
    definitions = zco.read_definitions(preprocess(open(cpp_path).read(), defines_for('FTLGameWin32.cpp', version)))
    logged = parse_log(log_path)

    state = zco.ScanState(binary)
    problems = 0
    base = None
    order = iter(logged)
    for d in definitions:
        state.trace = []
        pos = zco.scan(state, d.sig)
        if d.kind == 'func':
            name, address = next(order, (None, None))
            if name != d.name:
                print(f'UNKNOWN   {d.name}: the log has {name} here, the replay stopped')
                return 1
            if base is None and pos is not None:
                base = address - pos
            if pos is None or address - base != pos:
                print(f'UNKNOWN   {d.name}: the replay binds {"nothing" if pos is None else f"{pos + binary.vaddr:#x}"}, '
                      f'the log {address - base + binary.vaddr:#x}')
                problems += 1
                continue
        notes = [note for sig, window, hit in state.trace if sig.pattern for note in check(image, sig, window, hit)]
        for note in notes:
            kind = 'FRAGILE' if 'relocated bytes' in note else 'RISK'
            print(f'{kind:<9} {d.name}: {note}')
        problems += bool(notes)

    print(f'{problems} signature(s) depend on the load address' if problems else 'No signature depends on the load address')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
