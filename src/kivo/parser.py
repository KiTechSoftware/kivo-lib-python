"""Contextual Kivo grammar."""

import re
from dataclasses import dataclass

from .syntax import Token, fail


@dataclass
class Expr:
    kind: str
    value: object
    attrs: list
    token: Token


class Parser:
    def __init__(self, tokens, limits):
        self.ts = [t for t in tokens if t.kind != "comment"]
        self.i = self.depth = 0
        self.limits = limits

    def peek(self, offset=0):
        return self.ts[min(self.i + offset, len(self.ts) - 1)]

    def take(self):
        t = self.peek()
        if t.kind != "eof":
            self.i += 1
        return t

    def is_(self, k):
        return self.peek().kind == k

    def word(self, w, offset=0):
        t = self.peek(offset)
        return t.kind == "id" and t.text == w

    def accept(self, k):
        if self.is_(k):
            self.take()
            return True
        return False

    def need(self, k):
        if not self.accept(k):
            fail("SYNTAX", "parse", "expected " + k, self.peek())

    def enter(self):
        self.depth += 1
        if self.depth > self.limits.nesting:
            fail("RESOURCE", "parse", "nesting limit exceeded", self.peek())

    def lines(self):
        while self.accept("nl"):
            pass

    def boundary(self, punctuation):
        found = False
        while self.accept("nl"):
            found = True
        if self.peek().kind in punctuation:
            self.take()
            self.lines()
            found = True
        if not found:
            fail("SYNTAX", "parse", "expected separator", self.peek())

    def name(self):
        t = self.take()
        if t.kind not in ("id", "str"):
            fail("SYNTAX", "parse", "expected name", t)
        if t.kind == "id" and self.accept(":"):
            u = self.take()
            if u.kind not in ("id", "str"):
                fail("SYNTAX", "parse", "expected qualified name", u)
            return (t.text, u.text)
        return ("", t.text)

    def reference(self, start):
        t = self.take()
        if t.kind != "id" or t.start != start.end:
            fail("SYNTAX", "parse", "reference must be contiguous", t)
        alias, name, end, steps = "", t.text, t.end, []
        if self.is_(":") and self.peek().start == end:
            self.take()
            u = self.take()
            if u.kind != "id" or u.start != end + 1:
                fail("SYNTAX", "parse", "invalid imported reference", u)
            alias, name, end = name, u.text, u.end
        while self.peek().start == end and self.peek().kind in (".", "["):
            p = self.take()
            if p.kind == ".":
                attr = self.accept("@")
                u = self.take()
                if u.kind != "id":
                    fail("SYNTAX", "parse", "invalid selector", u)
                n, end = ("", u.text), u.end
                if self.is_(":") and self.peek().start == end:
                    self.take()
                    v = self.take()
                    if v.kind not in ("id", "str") or v.start != end + 1:
                        fail("SYNTAX", "parse", "invalid selector", v)
                    n, end = (u.text, v.text), v.end
                steps.append(("attribute" if attr else "property", n))
            else:
                attr = self.accept("@")
                u = self.take()
                if u.start != p.end + int(attr):
                    fail("SYNTAX", "parse", "selector must be contiguous", u)
                if attr and u.kind == "str":
                    step = ("attribute", ("", u.text))
                elif not attr and u.kind == "str":
                    step = ("property", ("", u.text))
                elif (
                    not attr
                    and u.kind == "num"
                    and re.fullmatch(r"0|[1-9][0-9]*", u.raw)
                    and len(u.raw) < 20
                ):
                    step = ("index", int(u.raw))
                else:
                    fail("SYNTAX", "parse", "invalid selector", u)
                close = self.take()
                if close.kind != "]" or close.start != u.end:
                    fail("SYNTAX", "parse", "invalid selector closing", close)
                end = close.end
                steps.append(step)
        return alias, name, steps

    def attrs(self):
        self.need("(")
        self.enter()
        try:
            self.lines()
            out = []
            while not self.is_(")"):
                self.need("@")
                n = self.name()
                nested = self.attrs() if self.is_("(") else []
                self.need("=")
                v = self.value()
                v.attrs = nested + v.attrs
                out.append((n, v))
                if not self.is_(")"):
                    self.boundary(",")
            if not out:
                fail("SYNTAX", "parse", "empty attributes", self.peek())
            self.take()
            return out
        finally:
            self.depth -= 1

    def named_ahead(self):
        i = 0
        if self.peek(i).kind not in ("id", "str"):
            return False
        i += 1
        if self.peek(i).kind == ":":
            i += 1
            if self.peek(i).kind not in ("id", "str"):
                return False
            i += 1
        if self.peek(i).kind == "(":
            d = 0
            while self.peek(i).kind != "eof":
                k = self.peek(i).kind
                i += 1
                d += (k == "(") - (k == ")")
                if d == 0:
                    break
        return self.peek(i).kind in ("=", ":=", "{")

    def selective(self):
        if self.peek(1).kind != "{":
            return False
        i, d = 1, 0
        while self.peek(i).kind != "eof":
            k = self.peek(i).kind
            d += (k == "{") - (k == "}")
            i += 1
            if d == 0:
                return self.word("from", i)
        return False

    def value(self):
        attrs = self.attrs() if self.is_("(") else []
        t = self.peek()
        if self.accept("{"):
            self.enter()
            try:
                v = self.statements("}", False)
                self.need("}")
            finally:
                self.depth -= 1
            kind = "object"
        elif self.accept("["):
            self.enter()
            try:
                self.lines()
                v = []
                while not self.is_("]"):
                    if self.is_("..."):
                        p = self.take()
                        v.append(("spread", self.reference(p)))
                    elif self.named_ahead():
                        n = self.name()
                        a = self.attrs() if self.is_("(") else []
                        if self.is_(":="):
                            fail("SYNTAX", "parse", "override requires an object member", self.peek())
                        self.accept("=")
                        e = self.value()
                        e.attrs = a + e.attrs
                        v.append((n, e))
                    else:
                        v.append((None, self.value()))
                    if not self.is_("]"):
                        self.boundary(",")
                self.take()
            finally:
                self.depth -= 1
            kind = "array"
        elif self.accept("$"):
            kind, v = "ref", self.reference(t)
        elif (
            t.kind in ("str", "multi", "num")
            or t.kind == "id"
            and t.text in ("true", "false", "null")
        ):
            self.take()
            kind, v = "scalar", (t.kind, t.text)
        else:
            fail("SYNTAX", "parse", "expected value", t)
        return Expr(kind, v, attrs, t)

    def statements(self, end="eof", root=True):
        out = []
        self.lines()
        while not self.is_(end):
            t = self.peek()
            public = False
            if (
                self.word("pub")
                and root
                and (self.word("define", 1) or self.word("import", 1))
            ):
                self.take()
                public = True
                if self.word("import") and not self.selective():
                    fail(
                        "SYNTAX",
                        "parse",
                        "only selective imports may be re-exported",
                        t,
                    )
            t, nxt = self.peek(), self.peek(1)
            if t.kind == "eof":
                fail("SYNTAX", "parse", "unexpected end", t)
            if self.word("define") and nxt.kind == "id":
                self.take()
                n = self.take().text
                if not self.accept("=") and not self.is_("{"):
                    fail("SYNTAX", "parse", "expected definition value", self.peek())
                kind, data = "define", (n, self.value(), public)
            elif self.word("namespace") and nxt.kind == "id":
                self.take()
                n = self.take().text
                self.need("=")
                u = self.take()
                if u.kind != "str":
                    fail("SYNTAX", "parse", "expected URI string", u)
                kind, data = "namespace", (n, u.text)
            elif self.word("import") and (nxt.kind == "str" or self.selective()):
                self.take()
                names, alias = [], ""
                if self.accept("{"):
                    while True:
                        u = self.take()
                        if u.kind != "id":
                            fail("SYNTAX", "parse", "expected imported name", u)
                        names.append(u.text)
                        if not self.accept(","):
                            break
                    self.need("}")
                    if not self.word("from"):
                        fail("SYNTAX", "parse", "expected from", self.peek())
                    self.take()
                u = self.take()
                if u.kind != "str":
                    fail("SYNTAX", "parse", "expected import path", u)
                if not names:
                    if not self.word("as"):
                        fail("SYNTAX", "parse", "expected import alias", self.peek())
                    self.take()
                    a = self.take()
                    if a.kind != "id":
                        fail("SYNTAX", "parse", "expected alias", a)
                    alias = a.text
                kind, data = "import", (u.text, alias, names, public)
            elif root and self.word("schema") and nxt.kind in ("{", "str"):
                self.take()
                kind = "schema"
                data = self.take().text if self.is_("str") else self.value()
            elif self.accept("..."):
                kind, data = "spread", self.reference(t)
            elif not root and self.accept("@"):
                n = self.name()
                a = self.attrs() if self.is_("(") else []
                self.need("=")
                v = self.value()
                v.attrs = a + v.attrs
                kind, data = "attribute", (n, v)
            elif self.word("override") and nxt.kind in ("id", "str"):
                self.take()
                n = self.name()
                self.need("=")
                kind, data = "override", (n, self.value())
            elif self.named_ahead():
                n = self.name()
                a = self.attrs() if self.is_("(") else []
                replace = self.is_(":=")
                if replace and a:
                    fail("SYNTAX", "parse", "override cannot have header attributes", self.peek())
                if replace:
                    self.take()
                else:
                    self.accept("=")
                v = self.value()
                v.attrs = a + v.attrs
                kind, data = "override" if replace else "property", (n, v)
            elif root and all(
                k not in ("property", "spread", "override") for k, _, _ in out
            ):
                kind, data = "root", self.value()
            else:
                fail("SYNTAX", "parse", "expected declaration", t)
            out.append((kind, data, t))
            if kind == "root":
                self.lines()
                if not self.is_(end):
                    fail("SYNTAX", "parse", "unexpected root content", self.peek())
                break
            if not self.is_(end):
                self.boundary(";" if root else ",;")
        return out
