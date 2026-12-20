#!/usr/bin/env python3
"""Check every HOOK_* declaration against the definition ZHL will bind it to.

A definition is registered under its name plus its mangled signature, and a hook
looks itself up the same way, so a hook installs only when some definition of that
name carries exactly the signature the hook declares: parameter types, const on a
reference, reference versus pointer, and the return type all count. A mismatch is
a refused hook and a dead build rather than a silent misbind.

That check runs per platform, on the machine that launches the game. This one runs
over every build separately, so a signature that only diverges on darwin or
win32 shows up here instead of on a player's machine.
"""

import re
import sys
from pathlib import Path
from preprocess import defines_for, preprocess

ROOT = Path(__file__).resolve().parent.parent

# The generated header for each platform `buildscripts/<platform>-<version>` compiles
OS_SOURCES = {
    'linux': 'FTLGameELF64.cpp',
    'darwin': 'FTLGameMacOSAMD64.cpp',
    'windows': 'FTLGameWin32.cpp',
}

# static FunctionDefinition funcObj("Class::name", typeid(void (Class::*)(int )), ".55", ...
DEFINITION_RE = re.compile(r'FunctionDefinition funcObj\("([^"]+)",\s*typeid\(([^;]*?)\),\s*"')

# HOOK_METHOD(Class, name, (int x) -> void), plus the _PRIORITY, STATIC and GLOBAL forms
HOOK_RE = re.compile(r'\bHOOK_(METHOD|STATIC|GLOBAL)(_PRIORITY)?\s*\(')

# Words the parameter-name stripper must not mistake for a parameter's name.
BUILTIN_TYPE_RE = re.compile(r'unsigned|signed|long|short|int|char|float|double|bool|void')

# The headers that define the hook macros; their #defines look like calls.
MACRO_SOURCES = {'zhl.h', 'zhl_private.h', 'zhl_internal.h'}

COMMENT_RE = re.compile(r'/\*.*?\*/|//[^\n]*', re.S)


def read_paren_group(text, open_index):
    """Return what sits between the parens opening at open_index, and its close."""
    depth = 0
    for index in range(open_index, len(text)):
        if text[index] == '(':
            depth += 1
        elif text[index] == ')':
            depth -= 1
            if depth == 0:
                return text[open_index + 1:index], index
    return None, len(text)


def split_top_level(text):
    """Split on commas that are not nested in parens, angle brackets or subscripts."""
    parts, depth, current, previous = [], 0, '', ''
    for char in text:
        if char in '(<[':
            depth += 1
        # The > of a trailing return type closes nothing; only a template's does.
        elif char in ')]' or (char == '>' and previous != '-'):
            depth -= 1
        if char == ',' and depth == 0:
            parts.append(current.strip())
            current = ''
        else:
            current += char
        previous = char
    if current.strip():
        parts.append(current.strip())
    return parts


def tidy(text):
    """One spelling for a type, so both sides compare equal and still read well.

    Spacing is the only thing that varies: a typeid prints "const std::string &"
    and "std::pair<int, int>" where a hook may write either with or without the
    spaces. Collapsing around the punctuation settles both without gluing words
    like "unsigned int" together.
    """
    collapsed = re.sub(r'\s+', ' ', text).strip()
    return re.sub(r'\s*([*&,<>])\s*', r'\1', collapsed)


def normalize_type(text):
    """Reduce a parameter to its type alone, so both sides compare like for like.

    A hook writes "const std::string &path" where a typeid prints "const std::string &".
    Top-level const on a by-value parameter is not part of a function's type in C++,
    so it is dropped rather than compared.
    """
    stripped = re.sub(r'\b(volatile|struct|class)\b', ' ', text).strip()
    # A parameter name follows either a sigil that binds to it ("Ship *ship")
    # or plain whitespace ("int upgrade").
    named = (re.match(r'^(.*[\*&])\s*([A-Za-z_]\w*)$', stripped)
             or re.match(r'^(.*[\w>\]])\s+([A-Za-z_]\w*)$', stripped))
    if named and not BUILTIN_TYPE_RE.fullmatch(named.group(2)):
        stripped = named.group(1)
    stripped = stripped.strip()
    if not stripped.endswith('&') and not stripped.endswith('*'):
        stripped = re.sub(r'^\s*const\b', '', stripped)
    return tidy(stripped)


# A signature is (return type, argument types, is a member function). Equal
# signatures mean equal mangled names, which is what ZHL matches on.
def from_typeid(text):
    """'CrewMember *(CrewBox::*)(int , int )' as written in a generated file."""
    params_open = text.rfind(')(')
    if params_open == -1:
        return None
    body, _ = read_paren_group(text, params_open + 1)
    if body is None:
        return None
    head = text[:params_open + 1]
    return (tidy(head[:head.rfind('(')]),
            tuple(normalize_type(p) for p in split_top_level(body)),
            '::*' in head)


def from_hook(text, is_member):
    """'(int mouseX, int mouseY) -> CrewMember*' as written in a HOOK_* macro."""
    if not text.startswith('('):
        return None
    body, close = read_paren_group(text, 0)
    tail = text[close + 1:].strip()
    if body is None or not tail.startswith('->'):
        return None
    return (tidy(tail[2:]),
            tuple(normalize_type(p) for p in split_top_level(body)),
            is_member)


def describe(signature):
    """What a signature actually is, split into the two halves that can differ."""
    if signature is None:
        return 'unreadable typeid'
    ret, params, _ = signature
    return f'return: {ret}   args: {", ".join(params) if params else "(none)"}'


def collect_builds():
    """Every build of buildscripts/<os>-<FTL version>: its generated file and defines."""
    builds = {}
    for folder in sorted((ROOT / 'buildscripts').glob('*-*.*.*')):
        os_name, version = folder.name.split('-', 1)
        if os_name in OS_SOURCES:
            builds[folder.name] = (OS_SOURCES[os_name], defines_for(OS_SOURCES[os_name], version))
    return builds


def collect_definitions(path, defines):
    """Every definition a build compiles from a generated file, grouped by the name it registers under."""
    grouped = {}
    for number, line in enumerate(preprocess(path.read_text(errors='replace'), defines).splitlines(), 1):
        match = DEFINITION_RE.search(line)
        if match:
            grouped.setdefault(match.group(1), []).append(
                (from_typeid(match.group(2).strip()), number))
    return grouped


def collect_hooks(builds):
    """Every HOOK_* in the tree, with the signature its author declared and the builds compiling it."""
    hooks = []
    for source in sorted(list(ROOT.rglob('*.cpp')) + list(ROOT.rglob('*.h'))):
        parts = source.parts
        if '.git' in parts or any(part.startswith('build-') for part in parts):
            continue
        if source.name.startswith('FTLGame') or source.name in MACRO_SOURCES:
            continue
        # Blank the comments, keeping newlines so line numbers still line up:
        # a hook inside /* ... */ is not a hook.
        raw = source.read_text(errors='replace')
        if not HOOK_RE.search(raw):
            continue
        text = COMMENT_RE.sub(lambda m: re.sub(r'[^\n]', ' ', m.group()),
                              raw)
        try:
            compiled = {build: preprocess(text, defines).split('\n') for build, (_, defines) in builds.items()}
        except ValueError as e:
            raise SystemExit(f'{source.relative_to(ROOT)}: {e}')
        for match in HOOK_RE.finditer(text):
            line_start = text.rfind('\n', 0, match.start()) + 1
            if text[line_start:match.start()].lstrip().startswith('#define'):
                continue  # this is the macro's own definition
            body, _ = read_paren_group(text, match.end() - 1)
            if body is None:
                continue
            arguments = split_top_level(body)
            kind, has_priority = match.group(1), bool(match.group(2))
            # HOOK_GLOBAL registers a bare name; the others prefix the class.
            leading = (1 if kind == 'GLOBAL' else 2) + (1 if has_priority else 0)
            if len(arguments) <= leading:
                continue
            line = text.count('\n', 0, match.start())
            hooks.append({
                'name': arguments[0] if kind == 'GLOBAL' else f'{arguments[0]}::{arguments[1]}',
                'declared': arguments[leading],
                'signature': from_hook(arguments[leading], is_member=(kind == 'METHOD')),
                'where': f'{source.relative_to(ROOT)}:{line + 1}',
                'builds': {build for build, lines in compiled.items() if lines[line].strip()},
            })
    return hooks


def main():
    builds = collect_builds()
    definitions, sources = {}, {}
    for build, (filename, defines) in builds.items():
        path = ROOT / 'generated' / filename
        if path.exists():
            definitions[build] = collect_definitions(path, defines)
            sources[build] = filename
    if not definitions:
        print('No FTLGame*.cpp found; run libzhlgen/parsefuncs.sh first.')
        return 1

    hooks = collect_hooks(builds)
    print(f'Hooks: {len(hooks)} | builds: {", ".join(definitions)}')

    mismatched, undefined = {}, {}
    counts = {build: [0, 0, 0] for build in definitions}

    # Each platform is judged on its own definitions: a name that exists only on
    # darwin is still missing on linux, and must be reported that way.
    # Hooks a build does not compile are skipped.
    for hook in hooks:
        if hook['signature'] is None:
            continue
        for build, grouped in definitions.items():
            if build not in hook['builds']:
                continue
            candidates = grouped.get(hook['name'])
            if not candidates:
                counts[build][2] += 1
                undefined.setdefault(hook['where'], (hook['name'], []))[1].append(build)
            elif any(signature == hook['signature'] for signature, _ in candidates):
                counts[build][0] += 1
            else:
                counts[build][1] += 1
                mismatched.setdefault(hook['where'], (hook, {}))[1][build] = candidates

    width = max(len(build) for build in definitions)
    for build, (resolved, bad, missing) in counts.items():
        print(f'  {build:<{width}}  resolve {resolved:>5}   MISMATCH {bad:>4}   name not defined {missing:>4}')

    unparsed = [hook for hook in hooks if hook['signature'] is None]
    if unparsed:
        print(f'\nSkipped, could not parse: {len(unparsed)}')
        for hook in unparsed:
            print(f'  {hook["name"]}  [{hook["where"]}]  {hook["declared"]}')

    if undefined:
        print(f'\nNAME NOT DEFINED: {len(undefined)}  (the hook fails to install on these builds)')
        for where, (name, missing) in sorted(undefined.items()):
            print(f'  {name}  [{where}]  missing on {", ".join(sorted(missing))}')

    if mismatched:
        print(f'\nSIGNATURE MISMATCHES: {len(mismatched)}')
        for where, (hook, per_build) in sorted(mismatched.items()):
            print(f'\n{hook["name"]}  [{where}]')
            print(f'  declared  {hook["declared"]}')
            print(f'  hook      {describe(hook["signature"])}')
            for build in sorted(per_build):
                for signature, line in per_build[build]:
                    print(f'  {build:<{width}}  {describe(signature)}   {sources[build]}:{line}')

    if undefined or mismatched:
        return 1
    print('\nEvery hook matches a definition signature on every platform.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
