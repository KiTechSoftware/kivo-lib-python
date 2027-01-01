"""Native Kivo values, resource bounds and canonical representation."""

from dataclasses import dataclass, field, fields

from .syntax import NUMBER, check_number, fail, id_continue, id_start
from .uri import valid_uri


@dataclass(frozen=True)
class Limits:
    sourceBytes: int = 1048576
    nesting: int = 128
    tokens: int = 100000
    visits: int = 100000
    expansionBytes: int = 8388608
    numericDigits: int = 4096
    decimalExponent: int = 10000
    commentDepth: int = 64
    importedDocuments: int = 256
    importDepth: int = 32
    aggregateBytes: int = 8388608
    aggregateTokens: int = 800000
    patternLength: int = 4096
    patternRepetition: int = 1000
    patternWork: int = 1000000
    schemaApplications: int = 100000

    def __post_init__(self):
        maxima = (
            16777216,
            128,
            1000000,
            1000000,
            67108864,
            4096,
            10000,
            256,
            1024,
            64,
            134217728,
            8000000,
            16384,
            1000,
            100000000,
            1000000,
        )
        for f, hi in zip(fields(self), maxima):
            n = getattr(self, f.name)
            if type(n) is not int or not 1 <= n <= hi:
                raise ValueError("limit outside supported bounds: " + f.name)


@dataclass
class Value:
    kind: str
    data: object = None
    attrs: dict = field(default_factory=dict)
    namespaces: dict = field(default_factory=dict, compare=False)


# Names are (namespace URI, local name). Array entries are (name or None, Value).
def decimal_int(n):
    if n == 0:
        return "0"
    chunks = []
    while n:
        n, r = divmod(n, 1000000000)
        chunks.append(r)
    return str(chunks[-1]) + "".join(f"{c:09d}" for c in reversed(chunks[:-1]))


def parse_decimal_int(s):
    n = 0
    for i in range(0, len(s), 9):
        chunk = s[i : i + 9]
        n = n * 10 ** len(chunk) + int(chunk)
    return n


def canonical_number(raw):
    s = raw.replace("_", "").lower().lstrip("+")
    negative = s.startswith("-")
    s = s.lstrip("-")
    if s.startswith(("0x", "0o", "0b")):
        digits = decimal_int(int(s, 0))
        power = 0
    else:
        mantissa, _, exp = s.partition("e")
        whole, _, frac = mantissa.partition(".")
        digits = whole + frac
        magnitude = exp.lstrip("+-0") or "0"
        power = (
            int(magnitude) * (-1 if exp.startswith("-") else 1) if exp else 0
        ) - len(frac)
    digits = digits.lstrip("0")
    if not digits:
        return "0"
    trimmed = digits.rstrip("0")
    power += len(digits) - len(trimmed)
    digits = trimmed
    sign = "-" if negative else ""

    def count(p):
        return (
            len(digits) + p if p >= 0 else len(digits) if len(digits) + p > 0 else 1 - p
        )

    def plain(p):
        if p >= 0:
            return digits + "0" * p
        split = len(digits) + p
        return (
            digits[:split] + "." + digits[split:]
            if split > 0
            else "0." + "0" * (-split) + digits
        )

    if count(power) <= 4096:
        return sign + plain(power)
    intervals = [
        (-10000, -10000),
        (-9999, -1000),
        (-999, -100),
        (-99, -10),
        (-9, -1),
        (0, 0),
        (1, 9),
        (10, 99),
        (100, 999),
        (1000, 9999),
        (10000, 10000),
    ]
    candidates = {
        max(a, min(b, x))
        for a, b in intervals
        for x in (power, power + len(digits) - 1, 0)
    }
    valid = [
        (count(power - e) + len(str(abs(e))), abs(e), e)
        for e in candidates
        if count(power - e) + len(str(abs(e))) <= 4096
    ]
    if valid:
        _, _, e = min(valid)
        return sign + plain(power - e) + "e" + str(e)
    if power >= 0:
        h = format(parse_decimal_int(digits) * 10**power, "x")
        if len(h) <= 4096:
            return sign + "0x" + h
    fail("RESOURCE", "lex", "number outside canonical profile")


def quote(s):
    esc = {
        '"': '\\"',
        "\\": "\\\\",
        "\b": "\\b",
        "\f": "\\f",
        "\n": "\\n",
        "\r": "\\r",
        "\t": "\\t",
    }
    return (
        '"'
        + "".join(esc.get(c, f"\\u{ord(c):04x}" if ord(c) < 32 else c) for c in s)
        + '"'
    )


def name_text(n, prefixes):
    uri, local = n
    local = (
        local
        if local and id_start(local[0]) and all(map(id_continue, local[1:]))
        else quote(local)
    )
    return (prefixes[uri] + ":" if uri else "") + local


def namespace_set(v):
    found = set()

    def walk(x):
        for n, a in x.attrs.items():
            if n[0]:
                found.add(n[0])
            walk(a)
        if x.kind == "object":
            for n, a in x.data.items():
                if n[0]:
                    found.add(n[0])
                walk(a)
        if x.kind == "array":
            for n, a in x.data:
                if n and n[0]:
                    found.add(n[0])
                walk(a)

    walk(v)
    return {u: "ns" + str(i + 1) for i, u in enumerate(sorted(found))}


def validate_value(value, limits=Limits()):
    """Check an application-constructed value before processing it."""
    visits = 0
    size = 0
    namespaces = set()
    active = set()

    def invalid(message):
        fail("REPRESENTATION", "validate", message)

    def scalar(s):
        if not isinstance(s, str):
            invalid("expected Unicode string")
        try:
            size = len(s.encode("utf8"))
        except UnicodeEncodeError:
            invalid("invalid Unicode scalar")
        if size > limits.expansionBytes:
            fail("RESOURCE", "resolve", "native value budget exceeded")

    def charge(s):
        nonlocal size
        size += len(s.encode("utf8"))
        if size > limits.expansionBytes:
            fail("RESOURCE", "resolve", "native value budget exceeded")

    def name(n):
        if not isinstance(n, tuple) or len(n) != 2:
            invalid("invalid expanded name")
        uri, local = n
        scalar(uri)
        scalar(local)
        charge(local)
        if uri and uri not in namespaces:
            namespaces.add(uri)
            charge(uri)
        if uri and not valid_uri(uri):
            invalid("invalid namespace URI")

    def walk(v, depth):
        nonlocal visits
        visits += 1
        if depth > limits.nesting or visits > limits.visits:
            fail("RESOURCE", "resolve", "native value budget exceeded")
        if not isinstance(v, Value):
            invalid("expected native value")
        if id(v) in active:
            invalid("cyclic native value")
        active.add(id(v))
        try:
            if not isinstance(v.attrs, dict):
                invalid("invalid attributes")
            for n, a in v.attrs.items():
                name(n)
                walk(a, depth + 1)
            if v.kind == "object":
                if not isinstance(v.data, dict):
                    invalid("invalid object")
                for n, a in v.data.items():
                    name(n)
                    walk(a, depth + 1)
            elif v.kind == "array":
                if not isinstance(v.data, list):
                    invalid("invalid array")
                for n, a in v.data:
                    if n is not None:
                        name(n)
                    walk(a, depth + 1)
            elif v.kind == "string":
                scalar(v.data)
                charge(v.data)
            elif v.kind == "number":
                if (
                    not isinstance(v.data, str)
                    or len(v.data) > 20020
                    or not NUMBER.fullmatch(v.data)
                ):
                    invalid("number is not canonical")
                check_number(v.data, Limits())
                if canonical_number(v.data) != v.data:
                    invalid("number is not canonical")
                charge(v.data)
            elif v.kind == "boolean":
                if type(v.data) is not bool:
                    invalid("invalid boolean")
            elif v.kind != "null" or v.data is not None:
                invalid("invalid native kind")
        finally:
            active.remove(id(v))

    walk(value, 0)
    return value


def envelope(v, limits=Limits()):
    validate_value(v, limits)
    ns = namespace_set(v)

    def name(n):
        return dict(local=n[1], **({"namespace": ns[n[0]]} if n[0] else {}))

    def node(x):
        r = {"@type": x.kind}
        if x.kind == "object":
            r["@value"] = [
                {"@name": name(n), "@value": node(a)} for n, a in sorted(x.data.items())
            ]
        elif x.kind == "array":
            r["@value"] = [
                {"@name": name(n), "@value": node(a)} if n else node(a)
                for n, a in x.data
            ]
        elif x.kind != "null":
            r["@value"] = x.data
        if x.attrs:
            r["@attributes"] = [
                {"@name": name(n), "@value": node(a)}
                for n, a in sorted(x.attrs.items())
            ]
        return r

    return {"@namespaces": {p: u for u, p in ns.items()}, "@value": node(v)}


def canonical(v, limits=Limits()):
    validate_value(v, limits)
    ns = namespace_set(v)

    def indent(d):
        return "    " * d

    def attrs(x, d):
        if not x.attrs:
            return ""
        entries = [
            indent(d + 1) + "@" + name_text(n, ns) + after(a, d + 1)
            for n, a in sorted(x.attrs.items())
        ]
        return "(\n" + ",\n".join(entries) + "\n" + indent(d) + ")"

    def after(x, d):
        return (" " + attrs(x, d) if x.attrs else "") + " = " + value(x, d, True)

    def named(n, x, d, root=False):
        s = name_text(n, ns) + (" " + attrs(x, d) if x.attrs else "")
        if x.kind == "object" and not (root and n == ("", "schema")):
            return s + " " + value(x, d, True)
        return s + " = " + value(x, d, True)

    def value(x, d, omit=False):
        if d > limits.nesting:
            fail("RESOURCE", "format", "output nesting exceeded")
        prefix = attrs(x, d) + " " if x.attrs and not omit else ""
        if x.kind == "object":
            rows = [
                indent(d + 1) + named(n, a, d + 1) for n, a in sorted(x.data.items())
            ]
            s = "{\n" + ",\n".join(rows) + "\n" + indent(d) + "}" if rows else "{}"
        elif x.kind == "array":
            rows = [
                indent(d + 1) + (named(n, a, d + 1) if n else value(a, d + 1))
                for n, a in x.data
            ]
            s = "[\n" + ",\n".join(rows) + "\n" + indent(d) + "]" if rows else "[]"
        elif x.kind == "string":
            s = quote(x.data)
        elif x.kind == "boolean":
            s = "true" if x.data else "false"
        elif x.kind == "null":
            s = "null"
        else:
            s = x.data
        return prefix + s

    out = "".join("namespace " + p + " = " + quote(u) + "\n" for u, p in ns.items())
    if v.kind == "object" and not v.attrs and v.data:
        out += "".join(named(n, a, 0, True) + "\n" for n, a in sorted(v.data.items()))
    else:
        out += value(v, 0) + "\n"
    if len(out.encode()) > limits.expansionBytes:
        fail("RESOURCE", "format", "output budget exceeded")
    return out
