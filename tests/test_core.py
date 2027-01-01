import unittest

from kivo import (
    KivoError,
    Limits,
    Value,
    canonical,
    envelope,
    format_source,
    read,
    validate,
)
from kivo.pattern import Pattern
from kivo.syntax import id_continue, id_start


class NativeTests(unittest.TestCase):
    def test_colon_overrides(self):
        value, _ = read("x = 1\nx := (@tag = true) 2")
        self.assertEqual(value.data["", "x"].data, "2")
        for source in ("x := 2", "a = [x := 2]", "x = 1\nx (@tag = true) := 2"):
            with self.assertRaises(KivoError):
                read(source)

    def test_external_value_budget(self):
        value = Value("array", [(None, Value("string", "abcd"))] * 10)
        with self.assertRaises(KivoError) as error:
            canonical(value, Limits(expansionBytes=20))
        self.assertEqual(error.exception.code, "KIVO_RESOURCE")

    def test_composition_and_names(self):
        source = """namespace n = "urn:example"
define base = { a = 1 }
server { ...base
 override a = 2
 n:host (@tag = "x") = "local" }
list = [n:item = 1, 2]"""
        v, _ = read(source)
        server = v.data["", "server"]
        self.assertEqual(server.data["", "a"].data, "2")
        self.assertEqual(server.data["urn:example", "host"].attrs["", "tag"].data, "x")
        self.assertEqual(envelope(read(canonical(v))[0]), envelope(v))

    def test_explicit_authority(self):
        with self.assertRaises(KivoError) as error:
            read('import "defaults" as d\nx = $d:a')
        self.assertEqual(error.exception.code, "KIVO_AUTHORITY")

        def resolver(_, path, kind):
            self.assertEqual((path, kind), ("defaults.conf.kivo", "import"))
            return path, "pub define a = 3"

        v, _ = read('import "defaults.conf" as d\nx = $d:a', resolver=resolver)
        self.assertEqual(v.data["", "x"].data, "3")

    def test_limits_and_schema(self):
        with self.assertRaises(KivoError) as error:
            read("x = 1", limits=Limits(tokens=1))
        self.assertEqual(error.exception.code, "KIVO_RESOURCE")
        v, _ = read("x = 1")
        ds = validate(
            v,
            associations=[
                {"format": "kivo", "inline": 'properties { x { type = "string" } }'}
            ],
        )
        self.assertEqual(ds[0].constraint, "type")

    def test_format(self):
        source = 'server { a = 0x10, b = "hello" }'
        for mode in ("standard", "inline", "compact"):
            formatted = format_source(source, mode)
            self.assertEqual(format_source(formatted, mode), formatted)
            self.assertEqual(envelope(read(formatted)[0]), envelope(read(source)[0]))

    def test_json_schema_budget_and_references(self):
        v, _ = read("x = 1")
        schema = '{"anyOf":[true,true,true]}'
        with self.assertRaises(KivoError) as e:
            validate(
                v,
                associations=[{"format": "json", "inline": schema}],
                mapping="json-compatible",
                limits=Limits(schemaApplications=2),
            )
        self.assertEqual(e.exception.code, "KIVO_RESOURCE")

        def resolver(from_, path, kind):
            if path == "root.json":
                return "root.json", '{"$ref":"shared.json"}'
            if path == "shared.json" and from_ == "root.json":
                return "shared.json", '{"$ref":"leaf.json"}'
            if path == "leaf.json" and from_ == "shared.json":
                return "leaf.json", '{"type":"object"}'
            raise PermissionError(path)

        self.assertEqual(
            validate(
                v,
                associations=[{"format": "json", "resource": "root.json"}],
                mapping="json-compatible",
                resolver=resolver,
            ),
            [],
        )

    def test_json_schema_exact_decimal(self):
        value, _ = read("x = 0.3")
        schema = '{"properties":{"x":{"multipleOf":0.1}}}'
        self.assertEqual(
            validate(
                value,
                associations=[{"format": "json", "inline": schema}],
                mapping="json-compatible",
            ),
            [],
        )
        value, _ = read("x = 0.3000000000000000000000000001")
        schema = '{"properties":{"x":{"maximum":0.3}}}'
        self.assertEqual(
            validate(
                value,
                associations=[{"format": "json", "inline": schema}],
                mapping="json-compatible",
            )[0].constraint,
            "maximum",
        )

    def test_schema_resource_snapshot(self):
        value, _ = read("x = 1")
        calls = []

        def resolver(from_, path, kind):
            calls.append(path)
            return "schema.json", '{"type":"object"}' if len(calls) == 1 else "false"

        association = {"format": "json", "resource": "schema.json"}
        self.assertEqual(
            validate(
                value,
                associations=[association, association],
                mapping="json-compatible",
                resolver=resolver,
            ),
            [],
        )
        self.assertEqual(calls, ["schema.json"])

    def test_patterns_do_not_backtrack(self):
        p = Pattern("(a+)+$", Limits())
        self.assertFalse(p.search("a" * 10000 + "!"))
        self.assertTrue(Pattern("^[a-z]{2,4}$", Limits()).search("abc"))
        self.assertFalse(Pattern("^[^a]+$", Limits()).search("ba"))
        self.assertTrue(Pattern("(ab|c){2,3}", Limits()).search("xxabc"))

    def test_reference_chain_and_namespace_uri(self):
        source = "\n".join(f"define a{i} = $a{i + 1}" for i in range(1500))
        value, _ = read(source + "\ndefine a1500 = 1\nx = $a0")
        self.assertEqual(value.data["", "x"].data, "1")
        for uri in ("urn:bad%ZZ", "urn:Ã©", "https://[broken]/"):
            with self.assertRaises(KivoError) as error:
                read(f'namespace p = "{uri}"\np:x = 1')
            self.assertEqual(error.exception.code, "KIVO_NAMESPACE")
        read('namespace p = "https://[::1]/a%20b"\np:x = 1')

    def test_json_schema_pattern_safety_and_unicode(self):
        value, _ = read('x = "Ù¡"')
        errors = validate(
            value,
            associations=[
                {
                    "format": "json",
                    "inline": {"properties": {"x": {"pattern": r"^\d+$"}}},
                }
            ],
            mapping="json-compatible",
        )
        self.assertEqual(errors[0].constraint, "pattern")
        value, _ = read('x = "' + "a" * 100 + '!"')
        try:
            errors = validate(
                value,
                associations=[
                    {
                        "format": "json",
                        "inline": {"properties": {"x": {"pattern": "^(a|aa)+$"}}},
                    }
                ],
                mapping="json-compatible",
            )
            self.assertEqual(errors[0].constraint, "pattern")
        except KivoError as error:
            self.assertEqual(error.code, "KIVO_RESOURCE")

    def test_unicode_identifier_boundaries(self):
        for c in ("a", "_", chr(0xe9), chr(0x4e2d)):
            self.assertTrue(id_start(c))
        self.assertFalse(id_start("0"))
        self.assertTrue(id_continue("0"))
        self.assertTrue(id_continue("-"))


if __name__ == "__main__":
    unittest.main()
