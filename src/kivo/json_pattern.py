"""Bounded matching for JSON Schema's ECMAScript-style regular expressions."""

from functools import lru_cache

import regex

from .syntax import fail

_SPACE = (
    r"\u0009-\u000d\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_SETS = {"d": "0-9", "w": "A-Za-z0-9_", "s": _SPACE}


@lru_cache(maxsize=256)
def compile_pattern(source):
    # ECMAScript shorthand classes differ from Python's Unicode defaults.
    out, i, in_class = [], 0, False
    while i < len(source):
        c = source[i]
        if c == "\\" and i + 1 < len(source):
            n = source[i + 1]
            if n.lower() in _SETS:
                chars = _SETS[n.lower()]
                out.append("[" + ("^" if n.isupper() else "") + chars + "]")
            else:
                out.append(c + n)
            i += 2
            continue
        if c == "[" and not in_class:
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        if not in_class and c == ".":
            out.append(r"[^\n\r\u2028\u2029]")
        elif not in_class and c == "$":
            out.append(r"\Z")
        else:
            out.append(c)
        i += 1
    return regex.compile("".join(out), regex.VERSION1)


def search(source, text, limits):
    if len(source) > limits.patternLength:
        fail("RESOURCE", "validate", "JSON schema pattern length exceeded")
    try:
        return compile_pattern(source).search(text, timeout=0.05) is not None
    except TimeoutError:
        fail("RESOURCE", "validate", "JSON schema pattern work exceeded")
    except regex.error:
        fail("SCHEMA", "schema", "invalid JSON schema pattern")
