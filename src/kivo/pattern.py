"""Portable scalar-pattern parser and non-backtracking matcher."""

from functools import lru_cache

from .syntax import fail

META = r"\.[](){}?*+|^$-"


class Pattern:
    def __init__(self, source, limits):
        if len(source) > limits.patternLength:
            fail("RESOURCE", "schema", "pattern length exceeded")
        self.s, self.i, self.l = source, 0, limits
        self.root = ("seq", ()) if not source else self.expression(0)
        if self.i != len(source):
            self.bad()

    def bad(self):
        fail("SCHEMA", "schema", "invalid portable pattern")

    def peek(self):
        return self.s[self.i] if self.i < len(self.s) else ""

    def take(self):
        c = self.peek()
        if not c:
            self.bad()
        self.i += 1
        return c

    def literal(self):
        c = self.take()
        if c == "\\":
            c = self.take()
            if c not in META:
                self.bad()
        return c

    def expression(self, depth):
        if depth > self.l.nesting:
            fail("RESOURCE", "schema", "pattern nesting exceeded")
        branches = []
        while True:
            seq = []
            while self.peek() and self.peek() not in ")|":
                c = self.peek()
                if c == "(":
                    self.take()
                    node = self.expression(depth + 1)
                    if self.take() != ")":
                        self.bad()
                elif c == "[":
                    self.take()
                    neg = self.peek() == "^"
                    if neg:
                        self.take()
                    ranges = []
                    while self.peek() and self.peek() != "]":
                        if self.peek() == "-":
                            self.bad()
                        a = self.literal()
                        b = a
                        if self.peek() == "-":
                            self.take()
                            if self.peek() in ("", "]", "-"):
                                self.bad()
                            b = self.literal()
                            if ord(b) < ord(a):
                                self.bad()
                        ranges.append((ord(a), ord(b)))
                    if not ranges or self.take() != "]":
                        self.bad()
                    node = ("class", neg, tuple(ranges))
                elif c in ".^$":
                    node = ("any",) if c == "." else ("anchor", self.take())
                    if c == ".":
                        self.take()
                else:
                    if c != "\\" and c in META:
                        self.bad()
                    node = ("literal", self.literal())
                q = self.peek()
                if q and q in "?*+{":
                    if node[0] == "anchor":
                        self.bad()
                    self.take()
                    lo, hi = {"?": (0, 1), "*": (0, None), "+": (1, None), "{": (0, 0)}[
                        q
                    ]
                    if q == "{":
                        lo = self.integer()
                        hi = lo
                        if self.peek() == ",":
                            self.take()
                            hi = None if self.peek() == "}" else self.integer()
                        if self.take() != "}" or hi is not None and hi < lo:
                            self.bad()
                    node = ("repeat", node, lo, hi)
                seq.append(node)
            if not seq:
                self.bad()
            branches.append(("seq", tuple(seq)))
            if self.peek() != "|":
                break
            self.take()
        return branches[0] if len(branches) == 1 else ("alt", tuple(branches))

    def integer(self):
        start = self.i
        while self.peek() and "0" <= self.peek() <= "9":
            self.i += 1
        if self.i == start:
            self.bad()
        digits = self.s[start : self.i].lstrip("0") or "0"
        if (
            len(digits) > len(str(self.l.patternRepetition))
            or int(digits) > self.l.patternRepetition
        ):
            fail("RESOURCE", "schema", "pattern repetition exceeded")
        return int(digits)

    def search(self, s):
        # Thompson states keep ambiguous repetitions from backtracking.
        code = [("match",)]
        calls = 0

        def emit(op):
            if len(code) >= 8192:
                raise OverflowError
            code.append(op)
            return len(code) - 1

        def compile_(node, end):
            nonlocal calls
            calls += 1
            if calls > 32768:
                raise OverflowError
            k = node[0]
            if k == "seq":
                for sub in reversed(node[1]):
                    end = compile_(sub, end)
                return end
            if k == "alt":
                starts = [compile_(sub, end) for sub in node[1]]
                start = starts[-1]
                for other in reversed(starts[:-1]):
                    start = emit(("split", other, start))
                return start
            if k == "repeat":
                _, sub, lo, hi = node
                if hi is None:
                    loop = emit(("pending",))
                    code[loop] = ("split", compile_(sub, loop), end)
                    end = loop
                else:
                    for _ in range(hi - lo):
                        end = emit(("split", compile_(sub, end), end))
                for _ in range(lo):
                    end = compile_(sub, end)
                return end
            return emit(("test", node, end))

        try:
            start = compile_(self.root, 0)
        except OverflowError:
            return self._search_positions(s)

        def closure(seeds, pos):
            seen = set()
            pending = list(seeds)
            while pending:
                i = pending.pop()
                if i in seen:
                    continue
                seen.add(i)
                op = code[i]
                if op[0] == "split":
                    pending.extend(op[1:])
                elif op[0] == "test" and op[1][0] == "anchor":
                    if pos == (0 if op[1][1] == "^" else len(s)):
                        pending.append(op[2])
            return seen

        active = set()
        for pos in range(len(s) + 1):
            active = closure(active | {start}, pos)
            if 0 in active:
                return True
            if pos == len(s):
                break
            following = set()
            for i in active:
                op = code[i]
                if op[0] != "test":
                    continue
                node = op[1]
                k = node[0]
                c = s[pos]
                if (
                    k == "literal"
                    and c == node[1]
                    or k == "any"
                    and c != "\n"
                    or k == "class"
                    and any(a <= ord(c) <= b for a, b in node[2]) != node[1]
                    and k == "class"
                ):
                    following.add(op[2])
            active = following
        return False

    def _search_positions(self, s):
        @lru_cache(maxsize=None)
        def ends(node, pos):
            k = node[0]
            if k == "literal":
                return (
                    frozenset((pos + 1,))
                    if pos < len(s) and s[pos] == node[1]
                    else frozenset()
                )
            if k == "any":
                return (
                    frozenset((pos + 1,))
                    if pos < len(s) and s[pos] != "\n"
                    else frozenset()
                )
            if k == "anchor":
                return (
                    frozenset((pos,))
                    if pos == (0 if node[1] == "^" else len(s))
                    else frozenset()
                )
            if k == "class":
                ok = pos < len(s) and any(a <= ord(s[pos]) <= b for a, b in node[2])
                return (
                    frozenset((pos + 1,))
                    if pos < len(s) and ok != node[1]
                    else frozenset()
                )
            if k == "alt":
                return frozenset().union(*(ends(n, pos) for n in node[1]))
            if k == "seq":
                positions = frozenset((pos,))
                for n in node[1]:
                    positions = frozenset().union(*(ends(n, p) for p in positions))
                    if not positions:
                        break
                return positions
            _, sub, lo, hi = node
            positions = frozenset((pos,))
            accepted = positions if lo == 0 else frozenset()
            count = 0
            while positions and (hi is None or count < hi):
                nxt = frozenset().union(*(ends(sub, p) for p in positions))
                count += 1
                if count >= lo:
                    accepted = accepted | nxt
                if nxt == positions:
                    if count < lo:
                        accepted = accepted | nxt
                    break
                positions = nxt
            return accepted

        return any(ends(self.root, i) for i in range(len(s) + 1))
