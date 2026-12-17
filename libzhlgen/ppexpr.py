"""C preprocessor #if expressions, same as libzhlgen/lua/ppexpr.lua. Unknown names are 0."""
import re

TOKEN_RE = re.compile(r'\s*(?:(?P<num>\d\w*)|(?P<name>[A-Za-z_]\w*)'
                      r'|(?P<op><<|>>|<=|>=|==|!=|&&|\|\||[()!~*/%+\-<>&|^?:]))')

BINARY_LEVELS = [
    {'|': lambda a, b: a | b},
    {'^': lambda a, b: a ^ b},
    {'&': lambda a, b: a & b},
    {'==': lambda a, b: int(a == b), '!=': lambda a, b: int(a != b)},
    {'<': lambda a, b: int(a < b), '<=': lambda a, b: int(a <= b),
     '>': lambda a, b: int(a > b), '>=': lambda a, b: int(a >= b)},
    {'<<': lambda a, b: a << b, '>>': lambda a, b: a >> b},
    {'+': lambda a, b: a + b, '-': lambda a, b: a - b},
    {'*': lambda a, b: a * b, '/': lambda a, b: _div(a, b), '%': lambda a, b: a - b * _div(a, b)},
]


def _div(a, b):
    if b == 0:
        raise ValueError('division by zero')
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def _number(text):
    digits = re.sub(r'[uUlL]+$', '', text)
    for pattern, base in ((r'0[xX][0-9a-fA-F]+', 16), (r'0[bB][01]+', 2), (r'0[0-7]*', 8), (r'\d+', 10)):
        if re.fullmatch(pattern, digits):
            return int(digits[2:] if base in (16, 2) else digits, base)
    raise ValueError(f"bad number '{text}'")


def _tokenize(expr):
    tokens, pos = [], 0
    while pos < len(expr):
        if expr[pos:].strip() == '':
            break
        m = TOKEN_RE.match(expr, pos)
        if not m:
            raise ValueError(f"unexpected '{expr[pos:].strip()[0]}'")
        kind = m.lastgroup
        tokens.append((kind, _number(m.group(kind)) if kind == 'num' else m.group(kind)))
        pos = m.end()
    return tokens


def evaluate(expr, defines):
    """The value of expr; defines maps names to integers."""
    tokens = _tokenize(expr)
    pos = 0

    def peek_op(value):
        return pos < len(tokens) and tokens[pos] == ('op', value)

    def take(value=None):
        nonlocal pos
        if pos >= len(tokens) or (value is not None and tokens[pos][1] != value):
            raise ValueError(f"expected '{value}'" if value else 'unexpected end')
        pos += 1
        return tokens[pos - 1]

    def primary():
        kind, value = take()
        if kind == 'num':
            return value
        if kind == 'op':
            if value == '(':
                v = conditional()
                take(')')
                return v
            if value == '!':
                return int(primary() == 0)
            if value == '~':
                return ~primary()
            if value == '-':
                return -primary()
            if value == '+':
                return primary()
            raise ValueError(f"unexpected '{value}'")
        if value == 'defined':
            paren = peek_op('(')
            if paren:
                take('(')
            kind, name = take()
            if kind != 'name':
                raise ValueError('defined needs a name')
            if paren:
                take(')')
            return int(name in defines)
        return defines.get(value, 0)

    def binary(level):
        nonlocal pos
        if level == len(BINARY_LEVELS):
            return primary()
        left = binary(level + 1)
        while pos < len(tokens) and tokens[pos][0] == 'op' and tokens[pos][1] in BINARY_LEVELS[level]:
            op = tokens[pos][1]
            pos += 1
            left = BINARY_LEVELS[level][op](left, binary(level + 1))
        return left

    def logical(op, operand, short):
        nonlocal pos
        left = operand()
        while peek_op(op):
            pos += 1
            right = operand()
            left = int(short(left != 0, right != 0))
        return left

    def logical_and():
        return logical('&&', lambda: binary(0), lambda a, b: a and b)

    def logical_or():
        return logical('||', logical_and, lambda a, b: a or b)

    def conditional():
        c = logical_or()
        if not peek_op('?'):
            return c
        take('?')
        a = conditional()
        take(':')
        b = conditional()
        return a if c else b

    value = conditional()
    if pos < len(tokens):
        raise ValueError(f"unexpected '{tokens[pos][1]}'")
    return value


def holds(expr, defines):
    return evaluate(expr, defines) != 0
