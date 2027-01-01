"""Resolution with explicit resource authority and operation-wide budgets."""

from dataclasses import dataclass, field

from .model import Limits, Value, canonical, canonical_number
from .parser import Parser
from .syntax import KivoError, fail, scan
from .uri import valid_uri


@dataclass
class Scope:
    parent: object = None
    identity: str = "<input>"
    depth: int = 0
    definitions: dict = field(default_factory=dict)
    namespaces: dict = field(default_factory=dict)
    aliases: dict = field(default_factory=dict)

    def lookup(self, table, key):
        s = self
        while s:
            m = getattr(s, table)
            if key in m:
                return m[key]
            s = s.parent
        return None

    def name(self, n):
        prefix, local = n
        if not prefix:
            return ("", local)
        uri = self.lookup("namespaces", prefix)
        if uri is None:
            fail("NAMESPACE", "resolve", "unknown namespace prefix")
        return (uri, local)


@dataclass
class Binding:
    expr: object
    scope: Scope
    state: int = 0
    value: object = None


def locate(error, identity, token):
    if isinstance(error, KivoError) and error.span is None:
        error.source = identity
        error.span = {"start": token.start, "end": token.end}
    elif (
        isinstance(error, KivoError)
        and error.source == "<input>"
        and identity != "<input>"
    ):
        error.source = identity
    return error


def parse(source, limits=Limits()):
    tokens = scan(source, limits)
    return Parser(tokens, limits).statements(), tokens


def node_count(v):
    return (
        1
        + sum(node_count(a) for a in v.attrs.values())
        + (
            sum(node_count(a) for a in v.data.values())
            if v.kind == "object"
            else sum(node_count(a) for _, a in v.data)
            if v.kind == "array"
            else 0
        )
    )


class Operation:
    def __init__(self, limits, resolver):
        self.limits, self.resolver = limits, resolver
        self.visits = self.bytes = self.source_bytes = self.tokens = 0
        self.cache, self.active, self.schemas = {}, set(), []
        self.heights = {}
        self.last_source = self.last_parse = None

    def charge(self, visits=1, size=0):
        self.visits += visits
        self.bytes += size
        if self.visits > self.limits.visits or self.bytes > self.limits.expansionBytes:
            fail("RESOURCE", "resolve", "resolution budget exceeded")

    def copied(self, v):
        self.charge(node_count(v), len(canonical(v, self.limits).encode()))

    def document(self, statements, tokens, source_size, identity, depth=0):
        if depth > self.limits.importDepth:
            fail("RESOURCE", "resolve", "import depth exceeded")
        self.source_bytes += source_size
        self.tokens += sum(t.kind not in ("nl", "comment", "eof") for t in tokens)
        if (
            self.source_bytes > self.limits.aggregateBytes
            or self.tokens > self.limits.aggregateTokens
        ):
            fail("RESOURCE", "resolve", "aggregate source budget exceeded")
        s = Scope(identity=identity, depth=depth)
        self.collect(statements, s)
        v = self.members(statements, s, True)
        public = {}
        for kind, data, _ in statements:
            if kind == "define" and data[2]:
                public[data[0]] = s.definitions[data[0]]
            elif kind == "import" and data[3]:
                for n in data[2]:
                    public[n] = s.definitions[n]
        return v, public

    def imported(self, s, path):
        if not path:
            fail("AUTHORITY", "resolve", "empty import path")
        if self.resolver is None:
            fail("AUTHORITY", "resolve", "external access denied")
        path = path if path.endswith(".kivo") else path + ".kivo"
        try:
            identity, content = self.resolver(s.identity, path, "import")
        except PermissionError:
            fail("AUTHORITY", "resolve", "resource access denied")
        except KivoError:
            raise
        except (OSError, KeyError):
            fail("IMPORT", "resolve", "resource unavailable")
        if not identity:
            fail("IMPORT", "resolve", "missing canonical identity")
        depth = s.depth + 1
        if depth > self.limits.importDepth:
            fail("RESOURCE", "resolve", "import depth exceeded")
        if identity in self.active:
            fail("CYCLE", "resolve", "circular import")
        if identity in self.cache:
            public, height = self.cache[identity]
            if depth + height > self.limits.importDepth:
                fail("RESOURCE", "resolve", "cached import depth exceeded")
            return public, height
        if len(self.cache) + len(self.active) > self.limits.importedDocuments:
            fail("RESOURCE", "resolve", "import count exceeded")
        content = content.encode() if isinstance(content, str) else bytes(content)
        if self.source_bytes + len(content) > self.limits.aggregateBytes:
            fail("RESOURCE", "resolve", "aggregate source budget exceeded")
        self.active.add(identity)
        count = len(self.schemas)
        try:
            if content == self.last_source:
                statements, tokens, token_count = self.last_parse
            else:
                tokens = scan(content, self.limits)
                token_count = sum(
                    t.kind not in ("nl", "comment", "eof") for t in tokens
                )
                if self.tokens + token_count > self.limits.aggregateTokens:
                    fail("RESOURCE", "resolve", "aggregate source budget exceeded")
                statements = Parser(tokens, self.limits).statements()
                self.last_source = content
                self.last_parse = statements, tokens, token_count
            if self.tokens + token_count > self.limits.aggregateTokens:
                fail("RESOURCE", "resolve", "aggregate source budget exceeded")
            self.heights[identity] = 0
            _, public = self.document(statements, tokens, len(content), identity, depth)
            height = self.heights[identity]
        except KivoError as e:
            if e.source == "<input>":
                e.source = identity
            raise
        finally:
            self.active.remove(identity)
            del self.schemas[count:]
        self.cache[identity] = public, height
        return public, height

    def collect(self, statements, s):
        for kind, data, tok in statements:
            try:
                if kind == "namespace":
                    n, uri = data
                    if n in s.namespaces:
                        fail("DUPLICATE", "resolve", "duplicate namespace")
                    if not valid_uri(uri):
                        fail("NAMESPACE", "resolve", "namespace must be absolute URI")
                    s.namespaces[n] = uri
                elif kind == "define":
                    n, expr, _ = data
                    if n in s.definitions:
                        fail("DUPLICATE", "resolve", "duplicate definition")
                    s.definitions[n] = Binding(expr, s)
            except KivoError as e:
                raise locate(e, s.identity, tok)
        for kind, data, tok in statements:
            if kind != "import":
                continue
            try:
                path, alias, names, _ = data
                public, height = self.imported(s, path)
                self.heights[s.identity] = max(
                    self.heights.get(s.identity, 0), height + 1
                )
                if alias:
                    if alias in s.aliases:
                        fail("DUPLICATE", "resolve", "duplicate import alias")
                    s.aliases[alias] = public
                for n in names:
                    if n not in public:
                        fail("IMPORT", "resolve", "definition is not public")
                    if n in s.definitions:
                        fail("DUPLICATE", "resolve", "import name collision")
                    s.definitions[n] = public[n]
            except KivoError as e:
                raise locate(e, s.identity, tok)

    def binding(self, b):
        pending = []
        while True:
            if b is None:
                fail("REFERENCE", "resolve", "missing definition")
            if b.state == 1:
                fail("CYCLE", "resolve", "circular reference")
            if b.state == 2:
                break
            b.state = 1
            pending.append(b)
            # Follow simple forward references iteratively. Evaluation below
            # still charges each source expression and each reference copy.
            if b.expr.kind != "ref" or b.expr.attrs:
                break
            self.charge()
            b = self.target(b.expr.value, b.scope)
        for item in reversed(pending):
            charged = item.expr.kind == "ref" and not item.expr.attrs
            item.value = self.eval(item.expr, item.scope, charged=charged)
            item.state = 2
        return pending[0].value if pending else b.value

    def target(self, r, s):
        alias, n, _ = r
        return (
            (s.lookup("aliases", alias) or {}).get(n)
            if alias
            else s.lookup("definitions", n)
        )

    def reference(self, r, s, spread=False):
        alias, n, steps = r
        b = self.target(r, s)
        v = self.binding(b)
        for kind, key in steps:
            if kind == "index":
                if v.kind != "array" or key >= len(v.data):
                    fail("REFERENCE", "resolve", "invalid index")
                v = v.data[key][1]
            else:
                key = s.name(key)
                table = (
                    v.attrs
                    if kind == "attribute"
                    else v.data
                    if v.kind == "object"
                    else {}
                )
                if key not in table:
                    fail("REFERENCE", "resolve", "missing selector")
                v = table[key]
        if not spread:
            self.copied(v)
        elif v.kind == "object":
            for a in v.data.values():
                self.copied(a)
        elif v.kind == "array":
            for _, a in v.data:
                self.copied(a)
        return v

    def eval(self, expr, s, *, charged=False):
        try:
            if not charged:
                self.charge()
            if expr.kind == "scalar":
                kind, x = expr.value
                if kind in ("str", "multi"):
                    v = Value("string", x)
                elif kind == "num":
                    v = Value("number", canonical_number(x))
                elif x == "null":
                    v = Value("null")
                else:
                    v = Value("boolean", x == "true")
            elif expr.kind == "ref":
                v = self.reference(expr.value, s)
            elif expr.kind == "object":
                child = Scope(s, s.identity, s.depth)
                self.collect(expr.value, child)
                v = self.members(expr.value, child)
            elif expr.kind == "array":
                items = []
                for n, x in expr.value:
                    if n == "spread":
                        self.charge()
                        a = self.reference(x, s, True)
                        if a.kind != "array":
                            fail("REFERENCE", "resolve", "spread requires array")
                        items.extend(a.data)
                    else:
                        a = self.eval(x, s)
                        items.append((s.name(n) if n is not None else None, a))
                v = Value("array", items)
            else:
                fail("REFERENCE", "resolve", "missing expression")
            if expr.attrs:
                attrs = dict(v.attrs)
                for n, a in expr.attrs:
                    n = s.name(n)
                    if n in attrs:
                        fail("DUPLICATE", "resolve", "duplicate attribute")
                    attrs[n] = self.eval(a, s)
                v = Value(v.kind, v.data, attrs, v.namespaces)
            return v
        except KivoError as e:
            raise locate(e, s.identity, expr.token)

    def members(self, statements, s, root=False):
        props, attrs = {}, {}
        namespaces = {}
        q = s
        while q:
            for k, v in q.namespaces.items():
                namespaces.setdefault(k, v)
            q = q.parent
        for kind, data, tok in statements:
            try:
                if kind == "define":
                    self.binding(s.definitions[data[0]])
                elif kind == "schema":
                    if root:
                        self.schemas.append(
                            ("kivo", self.eval(data, s))
                            if not isinstance(data, str)
                            else ("external", data)
                        )
                elif kind == "root":
                    return self.eval(data, s)
                elif kind in ("property", "attribute", "override"):
                    n, x = data
                    n = s.name(n)
                    table = attrs if kind == "attribute" else props
                    if n in table and kind != "override":
                        fail("DUPLICATE", "resolve", "duplicate name")
                    if n not in table and kind == "override":
                        fail("REFERENCE", "resolve", "override target missing")
                    table[n] = self.eval(x, s)
                elif kind == "spread":
                    self.charge()
                    v = self.reference(data, s, True)
                    if v.kind != "object":
                        fail("REFERENCE", "resolve", "spread requires object")
                    for n, a in v.data.items():
                        if n in props:
                            fail("DUPLICATE", "resolve", "duplicate spread property")
                        props[n] = a
            except KivoError as e:
                raise locate(e, s.identity, tok)
        return Value("object", props, attrs, namespaces)


def resolve(
    source, *, resolver=None, identity="<input>", limits=Limits(), version="1.0"
):
    if version != "1.0":
        fail("VERSION", "resolve", "unsupported specification version")
    try:
        statements, tokens = parse(source, limits)
        op = Operation(limits, resolver)
        op.active.add(identity)
        size = len(source.encode()) if isinstance(source, str) else len(source)
        value, _ = op.document(statements, tokens, size, identity)
        op.charge(0, len(canonical(value, limits).encode()))
        return value, op.schemas
    except RecursionError:
        fail("RESOURCE", "resolve", "runtime evaluation depth exceeded")
