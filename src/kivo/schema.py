"""Native schema checking and deterministic validation."""

from decimal import Decimal

from .model import Value, canonical
from .pattern import Pattern
from .syntax import KivoError, fail

TYPES = {"object", "array", "string", "number", "integer", "decimal", "boolean", "null"}
GROUPS = {
    "object": {"properties", "additionalProperties", "dependentRequired"},
    "number": {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"},
    "string": {"minLength", "maxLength", "pattern"},
    "array": {
        "minItems",
        "maxItems",
        "uniqueItems",
        "items",
        "elementNames",
        "additionalElementNames",
    },
}
COMMON = {"type", "attributes", "additionalAttributes", "required", "enum", "default"}
KEYS = COMMON.union(*GROUPS.values())


def matches(t, v):
    if t == "integer":
        return (
            v.kind == "number" and number(v.data) == number(v.data).to_integral_value()
        )
    if t == "decimal":
        return v.kind == "number" and not matches("integer", v)
    return t == v.kind


def number(s):
    return Decimal(int(s, 16)) if s.lstrip("-").startswith("0x") else Decimal(s)


def get(v, k, default=None):
    if v is None or v.kind != "object":
        return default
    return v.data.get(("", k), default)


def types(v):
    if v.kind == "string":
        return [v.data]
    if v.kind == "array" and all(n is None and a.kind == "string" for n, a in v.data):
        return [a.data for _, a in v.data]
    return []


def schema_fail(msg):
    fail("SCHEMA", "schema", msg)


def dependency_name(v, s):
    if v.kind != "string":
        schema_fail("invalid dependency name")
    if ":" in v.data:
        p, n = v.data.split(":", 1)
        if p not in s.namespaces:
            schema_fail("unknown dependency namespace")
        return s.namespaces[p], n
    return "", v.data


def check_schema(s, limits, child=False, depth=0):
    if depth > limits.nesting:
        fail("RESOURCE", "schema", "schema nesting exceeded")
    if s.kind != "object":
        schema_fail("schema must be an object")
    t = get(s, "type")
    ts = types(t) if t else []
    if t and (not ts or len(set(ts)) != len(ts) or any(x not in TYPES for x in ts)):
        schema_fail("invalid type")
    for (ns, k), v in sorted(s.data.items()):
        if ns or k not in KEYS:
            schema_fail("unknown schema keyword")
        for group, keys in GROUPS.items():
            allowed = {group, "integer", "decimal"} if group == "number" else {group}
            if k in keys and ts and not allowed.intersection(ts):
                schema_fail("incompatible constraint")
        if k == "required" and (not child or v.kind != "boolean"):
            schema_fail("invalid required")
        if (
            k
            in {
                "additionalProperties",
                "additionalAttributes",
                "additionalElementNames",
                "uniqueItems",
            }
            and v.kind != "boolean"
        ):
            schema_fail("expected boolean")
        if (
            k in {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}
            and v.kind != "number"
        ):
            schema_fail("expected number")
        if k in {"minLength", "maxLength", "minItems", "maxItems"}:
            if not matches("integer", v) or number(v.data) < 0:
                schema_fail("invalid size")
        if k == "pattern":
            if v.kind != "string":
                schema_fail("invalid pattern")
            pattern_check(v.data, limits)
        if k in {"properties", "attributes", "elementNames"}:
            if v.kind != "object":
                schema_fail("invalid schema map")
            for a in v.data.values():
                check_schema(a, limits, k != "elementNames", depth + 1)
        if k == "items":
            check_schema(v, limits, False, depth + 1)
        if k == "enum":
            if v.kind != "array" or not v.data:
                schema_fail("invalid enum")
            seen = set()
            for n, a in v.data:
                key = canonical(a, limits)
                if n is not None or key in seen:
                    schema_fail("invalid enum")
                seen.add(key)
        if k == "dependentRequired":
            if v.kind != "object":
                schema_fail("invalid dependency")
            for a in v.data.values():
                if a.kind != "array":
                    schema_fail("invalid dependency")
                names = [dependency_name(x, s) for _, x in a.data]
                if len(set(names)) != len(names):
                    schema_fail("duplicate dependency")
    for a, b in (
        ("minLength", "maxLength"),
        ("minItems", "maxItems"),
        ("minimum", "maximum"),
        ("exclusiveMinimum", "maximum"),
        ("minimum", "exclusiveMaximum"),
        ("exclusiveMinimum", "exclusiveMaximum"),
    ):
        x, y = get(s, a), get(s, b)
        if (
            x
            and y
            and (
                number(x.data) > number(y.data)
                or number(x.data) == number(y.data)
                and "exclusive" in a + b
            )
        ):
            schema_fail("inverted bounds")
    d = get(s, "default")
    if d and validate(d, s, limits, check=False):
        schema_fail("default does not satisfy schema")


def pattern_check(p, limits):
    return Pattern(p, limits)


def path_name(p, k, n):
    return p + [
        {"kind": k, "name": {"local": n[1], **({"namespace": n[0]} if n[0] else {})}}
    ]


def validate(v, s, limits, check=True):
    if check:
        check_schema(s, limits)
    ds, work = [], 0

    def violation(p, k):
        ds.append(
            KivoError(
                "KIVO_VALIDATION",
                "validate",
                "constraint failed: " + k,
                p,
                constraint=k,
            )
        )

    def walk(v, s, p):
        nonlocal work
        t = get(s, "type")
        if t and not any(matches(a, v) for a in types(t)):
            violation(p, "type")
        en = get(s, "enum")
        if en and not any(
            canonical(v, limits) == canonical(a, limits) for _, a in en.data
        ):
            violation(p, "enum")
        for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
            b = get(s, k)
            if b and v.kind == "number":
                x, y = number(v.data), number(b.data)
                if {
                    "minimum": x < y,
                    "maximum": x > y,
                    "exclusiveMinimum": x <= y,
                    "exclusiveMaximum": x >= y,
                }[k]:
                    violation(p, k)
        for k in ("minLength", "maxLength", "minItems", "maxItems"):
            b = get(s, k)
            if b and (
                v.kind == "string"
                and "Length" in k
                or v.kind == "array"
                and "Items" in k
            ):
                n = len(v.data)
                if n < number(b.data) if k.startswith("min") else n > number(b.data):
                    violation(p, k)
        pat = get(s, "pattern")
        if pat and v.kind == "string":
            work += (len(pat.data) + 1) * (len(v.data) + 1)
            if work > limits.patternWork:
                fail("RESOURCE", "schema", "pattern work exceeded")
            if not pattern_check(pat.data, limits).search(v.data):
                violation(p, "pattern")
        if v.kind == "array":
            unique = get(s, "uniqueItems")
            if unique and unique.data:
                seen = set()
                for n, a in v.data:
                    key = (n, canonical(a, limits))
                    if key in seen:
                        violation(p, "uniqueItems")
                        break
                    seen.add(key)
            items, names, extra = (
                get(s, "items"),
                get(s, "elementNames"),
                get(s, "additionalElementNames"),
            )
            for i, (n, a) in enumerate(v.data):
                q = p + [{"kind": "index", "index": i}]
                if items:
                    walk(a, items, q)
                if n and names and n in names.data:
                    walk(a, names.data[n], q)
                elif n and extra and not extra.data:
                    violation(q, "additionalElementNames")
        for key, kind, extra, actual in (
            (
                "properties",
                "property",
                "additionalProperties",
                v.data if v.kind == "object" else None,
            ),
            ("attributes", "attribute", "additionalAttributes", v.attrs),
        ):
            if actual is None:
                continue
            m = get(s, key)
            declared = m.data if m else {}
            for n, a in sorted(declared.items()):
                q = path_name(p, kind, n)
                if n in actual:
                    walk(actual[n], a, q)
                elif (get(a, "required") or Value("boolean", False)).data:
                    violation(q, "required")
            e = get(s, extra)
            if e and not e.data:
                for n in sorted(actual.keys() - declared.keys()):
                    violation(path_name(p, kind, n), extra)
        deps = get(s, "dependentRequired")
        if deps and v.kind == "object":
            for n, a in sorted(deps.data.items()):
                if n in v.data:
                    for _, x in a.data:
                        name = dependency_name(x, s)
                        if name not in v.data:
                            violation(
                                path_name(p, "property", name), "dependentRequired"
                            )

    walk(v, s, [])

    def key(d):
        return tuple(
            (
                x["kind"],
                x.get("name", {}).get("namespace", ""),
                x.get("name", {}).get("local", ""),
                x.get("index", 0),
            )
            for x in d.path
        ), d.constraint

    return sorted(ds, key=key)
