"""Validation of native Kivo schemas and explicitly mapped JSON Schema."""

import json
import math
from fractions import Fraction

from .json_pattern import search as json_pattern_search
from .model import validate_value
from .resolve import resolve
from .schema import check_schema, path_name, validate
from .syntax import KivoError, fail


def json_value(v):
    if v.attrs:
        fail("REPRESENTATION", "validate", "attributes cannot map to JSON")
    if v.kind == "object":
        if any(n[0] for n in v.data):
            fail("REPRESENTATION", "validate", "namespaces cannot map to JSON")
        return {n[1]: json_value(a) for n, a in v.data.items()}
    if v.kind == "array":
        if any(n is not None for n, _ in v.data):
            fail("REPRESENTATION", "validate", "named elements cannot map to JSON")
        return [json_value(a) for _, a in v.data]
    if v.kind == "number":
        n = (
            Fraction(int(v.data, 16))
            if v.data.lstrip("-").startswith("0x")
            else Fraction(v.data)
        )
        return n.numerator if n.denominator == 1 else n
    return v.data


def decode_json(data, limits):
    def pairs(items):
        d = {}
        for k, v in items:
            if k in d:
                raise ValueError("duplicate JSON key")
            d[k] = v
        return d

    def number(text):
        mantissa, _, exponent = text.lower().partition("e")
        magnitude = exponent.lstrip("+-0") or "0"
        if (
            sum(c.isdigit() for c in mantissa) > limits.numericDigits
            or len(magnitude) > 5
            or int(magnitude) > limits.decimalExponent
        ):
            fail("RESOURCE", "schema", "JSON number limit exceeded")
        n = Fraction(text)
        return n.numerator if n.denominator == 1 else n

    return json.loads(
        data,
        parse_float=number,
        parse_int=number,
        object_pairs_hook=pairs,
        parse_constant=lambda x: (_ for _ in ()).throw(ValueError("nonfinite number")),
    )


def normalize_json(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            fail("SCHEMA", "schema", "nonfinite JSON number")
        n = Fraction(str(value))
        return n.numerator if n.denominator == 1 else n
    if isinstance(value, list):
        return [normalize_json(v) for v in value]
    if isinstance(value, dict):
        return {k: normalize_json(v) for k, v in value.items()}
    return value


def validate_json(value, raw, limits, resolver, identity, budget):
    from urllib.parse import quote, urldefrag, urljoin

    from jsonschema import Draft202012Validator, ValidationError, validators
    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012

    def pattern_search(expression, text, limits):
        budget[1] += (len(expression) + 1) * (len(text) + 1)
        if budget[1] > limits.patternWork:
            fail("RESOURCE", "validate", "JSON schema pattern work exceeded")
        return json_pattern_search(expression, text, limits)

    if (
        isinstance(raw, (str, bytes))
        and len(raw.encode("utf8") if isinstance(raw, str) else raw)
        > limits.sourceBytes
    ):
        fail("RESOURCE", "schema", "schema source limit exceeded")
    try:
        schema = (
            decode_json(raw, limits)
            if isinstance(raw, (str, bytes))
            else normalize_json(raw)
        )
        Draft202012Validator.check_schema(schema)
        if (
            isinstance(schema, dict)
            and schema.get(
                "$schema", "https://json-schema.org/draft/2020-12/schema"
            ).rstrip("#")
            != "https://json-schema.org/draft/2020-12/schema"
        ):
            fail("SCHEMA", "schema", "unsupported JSON schema dialect")
    except KivoError:
        raise
    except Exception as e:
        fail("SCHEMA", "schema", "invalid JSON schema: " + str(e))
    base = (
        identity
        if identity.startswith(("https://", "http://", "file:"))
        else "https://kivo.invalid/" + quote(identity.lstrip("/"), safe="/")
    )
    owners, snapshots = {}, {}

    def index_refs(schema, uri, owner):
        if not isinstance(schema, dict):
            return
        uri = urljoin(uri, schema.get("$id", ""))
        for keyword in ("$ref", "$dynamicRef"):
            ref = schema.get(keyword)
            if isinstance(ref, str) and urldefrag(ref)[0]:
                target = urldefrag(urljoin(uri, ref))[0]
                owners.setdefault(target, (owner, urldefrag(ref)[0]))
        for keyword in ("$defs", "properties", "patternProperties", "dependentSchemas"):
            for sub in schema.get(keyword, {}).values():
                index_refs(sub, uri, owner)
        for keyword in ("allOf", "anyOf", "oneOf", "prefixItems"):
            for sub in schema.get(keyword, []):
                index_refs(sub, uri, owner)
        for keyword in (
            "items",
            "contains",
            "additionalProperties",
            "unevaluatedProperties",
            "unevaluatedItems",
            "propertyNames",
            "not",
            "if",
            "then",
            "else",
            "contentSchema",
        ):
            if keyword in schema:
                index_refs(schema[keyword], uri, owner)

    index_refs(schema, base, identity)

    def retrieve(uri):
        if resolver is None:
            fail("AUTHORITY", "schema", "schema access denied")
        owner, path = owners.get(
            uri, (identity, uri.removeprefix("https://kivo.invalid/"))
        )
        try:
            ident, content = resolver(owner, path, "schema")
        except PermissionError:
            fail("AUTHORITY", "schema", "schema access denied")
        except (KeyError, OSError):
            fail("IMPORT", "schema", "schema unavailable")
        if ident in snapshots:
            content = snapshots[ident]
        else:
            if (
                len(content) > limits.sourceBytes
                or len(snapshots) >= limits.importedDocuments
            ):
                fail("RESOURCE", "schema", "schema resource limit exceeded")
            snapshots[ident] = content
        try:
            obj = decode_json(content, limits)
            Draft202012Validator.check_schema(obj)
            index_refs(obj, uri, ident)
            return Resource.from_contents(obj, default_specification=DRAFT202012)
        except KivoError:
            raise
        except Exception:
            fail("SCHEMA", "schema", "invalid external JSON schema")

    registry = Registry(retrieve=retrieve).with_resource(
        base, Resource.from_contents(schema, default_specification=DRAFT202012)
    )
    base_cls = Draft202012Validator
    original = base_cls.descend

    def descend(self, *args, **kwargs):
        budget[0] += 1
        if budget[0] > limits.schemaApplications:
            fail("RESOURCE", "validate", "schema application budget exceeded")
        yield from original(self, *args, **kwargs)

    def alternatives(validator, choices, instance, schema):
        # Every alternative is evaluated, including those after a match.
        results = [
            list(validator.descend(instance, sub, schema_path=i))
            for i, sub in enumerate(choices)
        ]
        keyword = "oneOf" if choices is schema.get("oneOf") else "anyOf"
        matches = sum(not errors for errors in results)
        if not matches or keyword == "oneOf" and matches != 1:
            yield ValidationError(
                "schema alternatives did not match",
                context=[e for r in results for e in r],
            )

    def negation(validator, sub, instance, schema):
        if not list(validator.descend(instance, sub)):
            yield ValidationError("negated schema matched")

    def conditional(validator, sub, instance, schema):
        branch = "else" if list(validator.descend(instance, sub)) else "then"
        if branch in schema:
            yield from validator.descend(instance, schema[branch], schema_path=branch)

    def contains(validator, sub, instance, schema):
        if not validator.is_type(instance, "array"):
            return
        count = sum(not list(validator.descend(item, sub)) for item in instance)
        if (
            not schema.get("minContains", 1)
            <= count
            <= schema.get("maxContains", len(instance))
        ):
            yield ValidationError("contains count outside bounds")

    def pattern(validator, expression, instance, schema):
        if isinstance(instance, str) and not pattern_search(
            expression, instance, limits
        ):
            yield ValidationError("string does not match pattern")

    def pattern_properties(validator, patterns, instance, schema):
        if not isinstance(instance, dict):
            return
        for expression, sub in patterns.items():
            for key, value in instance.items():
                if pattern_search(expression, key, limits):
                    yield from validator.descend(
                        value, sub, path=key, schema_path=expression
                    )

    def extra_keys(instance, schema):
        props = schema.get("properties", {})
        patterns = schema.get("patternProperties", {})
        return [
            key
            for key in instance
            if key not in props
            and not any(pattern_search(p, key, limits) for p in patterns)
        ]

    def additional_properties(validator, sub, instance, schema):
        if not isinstance(instance, dict):
            return
        extras = extra_keys(instance, schema)
        if sub is False and extras:
            yield ValidationError("additional properties are not allowed")
        elif sub is not True and sub is not False:
            for key in extras:
                yield from validator.descend(instance[key], sub, path=key)

    def evaluated_keys(validator, instance, schema, skip_unevaluated=False):
        if isinstance(schema, bool):
            return set()
        keys = set(schema.get("properties", {})) & instance.keys()
        for key in instance:
            if any(
                pattern_search(p, key, limits)
                for p in schema.get("patternProperties", {})
            ):
                keys.add(key)
        if "additionalProperties" in schema:
            keys.update(extra_keys(instance, schema))
        for keyword in ("$ref", "$dynamicRef"):
            if keyword in schema:
                resolved = validator._resolver.lookup(schema[keyword])
                child = validator.evolve(
                    schema=resolved.contents, _resolver=resolved.resolver
                )
                keys.update(evaluated_keys(child, instance, resolved.contents))
        for key, sub in schema.get("dependentSchemas", {}).items():
            if key in instance:
                keys.update(evaluated_keys(validator, instance, sub))
        for keyword in ("allOf", "anyOf", "oneOf"):
            for sub in schema.get(keyword, []):
                if not list(validator.descend(instance, sub)):
                    keys.update(evaluated_keys(validator, instance, sub))
        if "if" in schema:
            matched = not list(validator.descend(instance, schema["if"]))
            if matched:
                keys.update(evaluated_keys(validator, instance, schema["if"]))
            branch = "then" if matched else "else"
            if branch in schema:
                keys.update(evaluated_keys(validator, instance, schema[branch]))
        if not skip_unevaluated and "unevaluatedProperties" in schema:
            keys.update(instance)
        return keys

    def unevaluated_properties(validator, sub, instance, schema):
        if not isinstance(instance, dict):
            return
        keys = evaluated_keys(validator, instance, schema, skip_unevaluated=True)
        extras = instance.keys() - keys
        if sub is False and extras:
            yield ValidationError("unevaluated properties are not allowed")
        elif sub is not True and sub is not False:
            for key in sorted(extras):
                yield from validator.descend(instance[key], sub, path=key)

    cls = validators.extend(
        base_cls,
        {
            "anyOf": alternatives,
            "oneOf": alternatives,
            "not": negation,
            "if": conditional,
            "contains": contains,
            "pattern": pattern,
            "patternProperties": pattern_properties,
            "additionalProperties": additional_properties,
            "unevaluatedProperties": unevaluated_properties,
        },
    )
    cls.descend = descend
    validator = cls(schema, registry=registry, _resolver=registry.resolver(base))
    try:
        budget[0] += 1
        if budget[0] > limits.schemaApplications:
            fail("RESOURCE", "validate", "schema application budget exceeded")
        errors = list(validator.iter_errors(json_value(value)))
    except KivoError:
        raise
    except Exception as e:
        cause = e
        while cause:
            if isinstance(cause, KivoError):
                raise cause
            cause = cause.__cause__
        fail("SCHEMA", "schema", "JSON schema evaluation failed")
    result = []

    def add(path, key):
        p = []
        for n in path:
            p = (
                p + [{"kind": "index", "index": n}]
                if isinstance(n, int)
                else path_name(p, "property", ("", n))
            )
        result.append(
            KivoError(
                "KIVO_VALIDATION",
                "validate",
                "constraint failed: " + key,
                p,
                constraint=key,
            )
        )

    def visit(e):
        if e.context:
            for c in e.context:
                visit(c)
        elif e.validator == "required" and isinstance(e.instance, dict):
            for k in e.validator_value:
                if k not in e.instance:
                    add(list(e.absolute_path) + [k], "required")
        else:
            add(list(e.absolute_path), e.validator or "schema")

    for e in errors:
        visit(e)
    return result


def validate_document(
    value,
    declared,
    associations,
    limits,
    resolver=None,
    identity="<input>",
    mapping=None,
):
    validate_value(value, limits)
    if resolver is not None:
        original, requests, snapshots = resolver, {}, {}

        def resolver(from_, path, kind):
            key = (from_, path, kind)
            if key not in requests:
                ident, content = original(from_, path, kind)
                content = content if isinstance(content, str) else bytes(content)
                requests[key] = (ident, kind)
                snapshots.setdefault((ident, kind), content)
            return requests[key][0], snapshots[requests[key]]

    diagnostics = []
    budget = [0, 0]
    all_schemas = list(declared)
    for a in associations:
        if a["format"] == "kivo" and "inline" in a:
            s, _ = resolve(
                a["inline"], resolver=resolver, identity=identity, limits=limits
            )
            all_schemas.append(("kivo", s))
        elif "inline" in a:
            all_schemas.append(("json-inline", a["inline"]))
        else:
            all_schemas.append((a["format"] + "-resource", a.get("resource", "")))
    for kind, s in all_schemas:
        identity_for_schema = "inline.json"
        if kind in ("external", "kivo-resource", "json-resource"):
            if resolver is None:
                fail("AUTHORITY", "schema", "schema access denied")
            try:
                ident, content = resolver(identity, s, "schema")
            except PermissionError:
                fail("AUTHORITY", "schema", "schema access denied")
            except (KeyError, OSError):
                fail("IMPORT", "schema", "schema unavailable")
            if kind == "kivo-resource" or kind == "external" and s.endswith(".kivo"):
                s, _ = resolve(
                    content, resolver=resolver, identity=ident, limits=limits
                )
                kind = "kivo"
            else:
                kind, s, identity_for_schema = "json-inline", content, ident
        if kind == "kivo":
            check_schema(s, limits)
            diagnostics.extend(validate(value, s, limits, check=False))
        elif kind == "json-inline":
            if mapping != "json-compatible":
                fail("REPRESENTATION", "validate", "explicit JSON mapping required")
            diagnostics.extend(
                validate_json(value, s, limits, resolver, identity_for_schema, budget)
            )
        else:
            fail("SCHEMA", "schema", "unsupported schema format")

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

    return sorted(diagnostics, key=key)
