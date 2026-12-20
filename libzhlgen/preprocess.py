"""Which files (or rather lines) a build compiles for offline checks.

preprocess() blanks every line of an #if branch the build does not take, so line
numbers still point at the correct original line. Conditions are evaluated by ppexpr.py;
Ignores #define & #include as they arent related to the scan. (Should not at least)
"""
import re

from ppexpr import evaluate

DEFAULT_VERSION = 10613

# Defined that the compiler and CMakeLists.txt define for each header
PLATFORM_DEFINES = {
    'FTLGameELF64.cpp': ('__linux__', '__x86_64__', '__amd64__'),
    'FTLGameELF32.cpp': ('__linux__', '__i386__'),
    'FTLGameMacOSAMD64.cpp': ('__APPLE__', '__x86_64__', '__amd64__'),
    'FTLGameWin32.cpp': ('_WIN32', 'WIN32', '__i386__', 'USE_DISCORD'),
}

DIRECTIVE = re.compile(r'^\s*#\s*(if|ifdef|ifndef|elif|elifdef|elifndef|else|endif)\b(.*)$')
COMMENT = re.compile(r'/\*.*?\*/|//.*')


def version_num(version):
    """'1.6.13' -> 10613"""
    a, b, c = (int(x) for x in version.split('.'))
    return a * 10000 + b * 100 + c


def defines_for(source, version=DEFAULT_VERSION):
    """The preprocessor code needed for builds with shared source files (e.g. FTLGameWin32.cpp)."""
    defines = dict.fromkeys(PLATFORM_DEFINES[source], 1)
    defines['FTL_VERSION_NUM'] = version_num(version) if isinstance(version, str) else version
    return defines


def _holds(kind, rest, defines):
    rest = COMMENT.sub('', rest).strip()
    if kind.endswith('ifdef'):
        return rest in defines
    if kind.endswith('ifndef'):
        return rest not in defines
    return evaluate(rest, defines) != 0


def preprocess(text, defines):
    out, stack, active = [], [], True   # A stack to store multiple levels of preprocessor code
    lines = text.split('\n')
    number = 0
    while number < len(lines):
        line = lines[number]
        number += 1
        m = DIRECTIVE.match(line)
        if not m:
            out.append(line if active else '')
            continue
        while line.endswith('\\') and number < len(lines):  # Directive continues on the next line via \
            line = line[:-1] + ' ' + lines[number]
            number += 1
            out.append('')
        m = DIRECTIVE.match(line)
        kind, rest = m.groups()
        try:
            if kind.startswith('if'):
                stack.append((active, active and _holds(kind, rest, defines)))
                active = stack[-1][1]
            elif kind == 'endif':
                active = stack.pop()[0]
            else:
                outer, taken = stack[-1]
                active = outer and not taken and (kind == 'else' or _holds(kind, rest, defines))
                stack[-1] = (outer, taken or active)
        except (ValueError, IndexError) as e:
            raise ValueError(f'line {number}: {line.strip()}: {e or "unbalanced"}') from None
        out.append('')
    return '\n'.join(out)
