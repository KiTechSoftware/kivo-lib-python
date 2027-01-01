"""Source layout preserving comments and literal spellings."""

from .model import Limits
from .resolve import parse
from .syntax import fail


def format_source(source, mode="standard", limits=Limits()):
    if mode not in ("standard", "inline", "compact"):
        raise ValueError("unknown format mode")
    _, ts = parse(source, limits)
    data = source.encode() if isinstance(source, str) else source

    def isopen(k):
        return k in ("{", "[", "(")

    def isclose(k):
        return k in ("}", "]", ")")

    def linecomment(t):
        return t.kind == "comment" and t.raw.startswith(("//", "#"))

    sig = [
        (i, t)
        for i, t in enumerate(ts)
        if t.kind not in ("nl", "eof", "comment", ",", ";")
    ]
    selector, multi, path = set(), {}, False
    for j, (_, t) in enumerate(sig):
        if j and sig[j - 1][1].end != t.start:
            path = False
        if t.kind in ("$", "..."):
            path = True
            continue
        if path:
            if t.kind == "[":
                selector.add(j)
            elif t.kind not in ("]", ".", "@", ":", "id", "str", "num"):
                path = False
    opens = []
    for j, (i, t) in enumerate(sig):
        if isopen(t.kind):
            opens.append(j)
        elif isclose(t.kind) and opens:
            k = opens.pop()
            inner = ts[sig[k][0] + 1 : i]
            multi[k] = k not in selector and (
                mode == "standard"
                or mode == "inline"
                and any(
                    x.kind == "multi"
                    or linecomment(x)
                    or x.kind == "comment"
                    and "\n" in x.raw
                    for x in inner
                )
            )
    out = []
    stack = []

    def newline(d, n):
        out.append("\n" * n + "    " * d)

    def comments(start, end, first, last, depth, force):
        cursor = start
        wrote = False
        for c in ts[first:last]:
            if c.kind != "comment":
                continue
            gap = data[cursor : c.start]
            lines = gap.count(b"\n")
            if lines:
                if cursor != start or out:
                    newline(depth, lines)
            elif out and (gap or mode != "compact"):
                out.append(" ")
            out.append(c.raw)
            cursor = c.end
            wrote = True
        if not wrote:
            return
        lines = data[cursor:end].count(b"\n")
        if lines or force:
            newline(depth, lines or 1)
        elif end < len(data):
            out.append(" ")

    if not sig:
        comments(0, len(data), 0, len(ts), 0, False)
    else:
        comments(0, sig[0][1].start, 0, sig[0][0], 0, False)
        for j, (i, t) in enumerate(sig):
            if j:
                pi, p = sig[j - 1]
                gap = ts[pi + 1 : i]
                boundary = any(x.kind in ("nl", ",", ";") for x in gap)
                hascomments = any(x.kind == "comment" for x in gap)
                depth = len(stack) - int(isclose(t.kind) and bool(stack))
                m = bool(stack and stack[-1])
                items = not isopen(p.kind) and not isclose(t.kind)
                if hascomments:
                    if boundary and items:
                        if stack:
                            out.append(",")
                        elif mode == "compact" and not any(map(linecomment, gap)):
                            out.append(";")
                    force = (
                        m
                        and (isopen(p.kind) or isclose(t.kind) or boundary)
                        or not stack
                        and boundary
                        and mode != "compact"
                    )
                    comments(p.end, t.start, pi + 1, i, depth, force)
                elif isclose(t.kind):
                    if not isopen(p.kind) and m:
                        newline(depth, 1)
                elif isopen(p.kind):
                    if m:
                        newline(depth, 1)
                elif boundary:
                    if depth == 0:
                        if mode == "compact":
                            out.append(";")
                        else:
                            newline(0, 1)
                    elif m:
                        out.append(",")
                        newline(depth, 1)
                    else:
                        out.append("," + ("" if mode == "compact" else " "))
                else:
                    space = True
                    if t.kind == "[" and j in selector:
                        space = False
                    elif t.kind in ("=", ":=") or p.kind in ("=", ":=") or t.kind in ("(", "{", "["):
                        space = mode != "compact"
                    elif t.kind in (":", ".") or p.kind in (":", ".", "@", "$", "..."):
                        space = False
                    if space:
                        out.append(" ")
            if isclose(t.kind) and stack:
                stack.pop()
            out.append(t.raw)
            if isopen(t.kind):
                stack.append(multi.get(j, False))
        i, t = sig[-1]
        comments(t.end, len(data), i + 1, len(ts), 0, False)
    result = "".join(out)
    if not result.endswith("\n"):
        result += "\n"
    if len(result.encode()) > limits.expansionBytes:
        fail("RESOURCE", "format", "output budget exceeded")
    return result
