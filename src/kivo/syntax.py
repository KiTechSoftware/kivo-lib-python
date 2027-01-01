"""Kivo source tokens and recursive-descent parser."""

from __future__ import annotations

import bisect
import json
import re
from dataclasses import dataclass
from importlib.resources import files

_RANGES = json.loads(
    files("kivo").joinpath("xid-ranges.json").read_text(encoding="utf8")
)
_ENDS = {k: [r[1] for r in _RANGES[k]] for k in ("XID_Start", "XID_Continue")}


def _in_range(c, key):
    n = ord(c)
    i = bisect.bisect_left(_ENDS[key], n)
    return i < len(_ENDS[key]) and _RANGES[key][i][0] <= n


def id_start(c):
    return c == "_" or _in_range(c, "XID_Start")


def id_continue(c):
    return c in "_-" or _in_range(c, "XID_Continue")


class KivoError(Exception):
    def __init__(
        self, code, phase, message, path=(), source=None, span=None, constraint=None
    ):
        super().__init__(message)
        self.code, self.phase, self.path = code, phase, list(path)
        self.source, self.span, self.constraint = source, span, constraint

    def diagnostic(self):
        d = dict(code=self.code, phase=self.phase, path=self.path, message=str(self))
        for key in ("source", "span", "constraint"):
            if getattr(self, key) is not None:
                d[key] = getattr(self, key)
        return d


def fail(code, phase, message, token=None):
    span = None if token is None else {"start": token.start, "end": token.end}
    raise KivoError(
        "KIVO_" + code, phase, message, source="<input>" if span else None, span=span
    )


@dataclass
class Token:
    kind: str
    raw: str
    text: str
    start: int
    end: int


NUMBER = re.compile(
    r"[+-]?(?:0[xX][0-9a-fA-F](?:_?[0-9a-fA-F])*|0[bB][01](?:_?[01])*|0[oO][0-7](?:_?[0-7])*|(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*)?(?:[eE][+-]?[0-9](?:_?[0-9])*)?)\Z"
)


def check_number(raw, limits, token=None):
    if not NUMBER.fullmatch(raw):
        fail("SYNTAX", "lex", "invalid number", token)
    s = raw.replace("_", "").lstrip("+-").lower()
    if s.startswith(("0x", "0o", "0b")):
        digits = len(s) - 2
    else:
        digits = sum(c.isdigit() for c in s)
        if "e" in s:
            e = s.split("e")[1]
            magnitude = e.lstrip("+-0") or "0"
            if len(magnitude) > 5 or int(magnitude) > limits.decimalExponent:
                fail("RESOURCE", "lex", "decimal exponent limit exceeded", token)
    if digits > limits.numericDigits:
        fail("RESOURCE", "lex", "numeric digit limit exceeded", token)


def scan(source, limits):
    if isinstance(source, bytes):
        try:
            source = source.decode("utf8")
        except UnicodeDecodeError:
            fail("SYNTAX", "lex", "invalid UTF-8", Token("", "", "", 0, len(source)))
    try:
        size = len(source.encode("utf8"))
    except UnicodeEncodeError:
        fail("SYNTAX", "lex", "invalid Unicode scalar")
    if size > limits.sourceBytes:
        fail("RESOURCE", "lex", "source limit exceeded")
    offsets = [0]
    for c in source:
        offsets.append(offsets[-1] + len(c.encode("utf8")))
    out = []
    i = 1 if source.startswith("\ufeff") else 0
    count = 0
    n = len(source)

    def add(k, a, b, text=""):
        nonlocal count
        t = Token(k, source[a:b], text, offsets[a], offsets[b])
        if k not in ("nl", "comment", "eof"):
            count += 1
            if count > limits.tokens:
                fail("RESOURCE", "lex", "token limit exceeded", t)
        out.append(t)
        return t

    def err(a, b, msg):
        fail("SYNTAX", "lex", msg, Token("", "", "", offsets[a], offsets[b]))

    while i < n:
        a = i
        c = source[i]
        if c in " \t":
            i += 1
        elif c == "\n" or source.startswith("\r\n", i):
            i += 2 if c == "\r" else 1
            add("nl", a, i)
        elif c == "#" or source.startswith("//", i):
            while i < n and source[i] not in "\r\n":
                i += 1
            add("comment", a, i)
        elif source.startswith("/*", i):
            i += 2
            depth = 1
            while i < n and depth:
                if source.startswith("/*", i):
                    depth += 1
                    i += 2
                    if depth > limits.commentDepth:
                        fail("RESOURCE", "lex", "comment depth exceeded")
                elif source.startswith("*/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth:
                err(a, i, "unclosed comment")
            add("comment", a, i)
        elif c in "\"'":
            delim = c * (3 if source.startswith(c * 3, i) else 1)
            i += len(delim)
            chars = []
            while i < n and not source.startswith(delim, i):
                x = source[i]
                if len(delim) == 1 and ord(x) < 32:
                    err(i, i + 1, "control in string")
                i += 1
                if c == '"' and x == "\\":
                    if i == n:
                        break
                    e = source[i]
                    i += 1
                    escapes = {
                        '"': '"',
                        "\\": "\\",
                        "/": "/",
                        "b": "\b",
                        "f": "\f",
                        "n": "\n",
                        "r": "\r",
                        "t": "\t",
                    }
                    if e in escapes:
                        x = escapes[e]
                    elif e == "u":
                        h = source[i : i + 4]
                        if len(h) != 4 or not re.fullmatch("[0-9a-fA-F]{4}", h):
                            err(a, i, "invalid Unicode escape")
                        u = int(h, 16)
                        i += 4
                        if 0xD800 <= u <= 0xDBFF:
                            h = source[i + 2 : i + 6]
                            if (
                                not source.startswith("\\u", i)
                                or not re.fullmatch("[0-9a-fA-F]{4}", h)
                                or not 0xDC00 <= int(h, 16) <= 0xDFFF
                            ):
                                err(a, i, "unpaired surrogate")
                            u = 0x10000 + ((u - 0xD800) << 10) + int(h, 16) - 0xDC00
                            i += 6
                        elif 0xDC00 <= u <= 0xDFFF:
                            err(a, i, "unpaired surrogate")
                        x = chr(u)
                    else:
                        err(i - 2, i, "invalid escape")
                chars.append(x)
            if i == n:
                err(a, i, "unclosed string")
            i += len(delim)
            add("multi" if len(delim) == 3 else "str", a, i, "".join(chars))
        elif source.startswith(":=", i):
            i += 2
            add(":=", a, i)
        elif source.startswith("...", i):
            i += 3
            add("...", a, i)
        elif c in "{}[]()=,;@$:.":
            i += 1
            add(c, a, i)
        elif id_start(c):
            i += 1
            while i < n and id_continue(source[i]):
                i += 1
            add("id", a, i, source[a:i])
        elif c in "+-" or "0" <= c <= "9":
            i += 1
            while (
                i < n
                and source[i]
                in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.+-"
            ):
                i += 1
            t = Token("num", source[a:i], source[a:i], offsets[a], offsets[i])
            check_number(t.raw, limits, t)
            add("num", a, i, t.raw)
        else:
            err(i, i + 1, "unexpected scalar")
    add("eof", n, n)
    return out
