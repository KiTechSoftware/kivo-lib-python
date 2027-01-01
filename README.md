# Kivo for Python

Native Kivo 1.0 processing for Python 3.11 and later. The [language standard](https://github.com/daijingroup/kivo/blob/main/spec/kivo-1.0.md) defines the language. This package does not perform external format conversions.

## Installation

From the repository root

```sh
python -m pip install -e .
```

## Usage

```python
from kivo import read, canonical, format_source, validate

value, schemas = read('server { port = 8080 }')
print(value.data["", "server"].data["", "port"].data)
print(canonical(value))
print(format_source('server { port = 8080 }', "inline"))
diagnostics = validate(value, schemas, associations=[
    {"format": "kivo", "inline": 'properties { server { type = "object" } }'}
])
```

`read` returns a native `Value` and declared schema associations. Object and attribute names are keyed by `(namespace URI, local name)` tuples. Numbers retain their exact canonical spelling in `data`. Arrays retain element names and metadata. Use `parse_source` for syntax-only checking and `resolve_source` for subsequent resolution. `envelope` exposes the lossless native representation.

Imports and external schema resources are denied by default. Supply a resolver with signature `(from_identity, path, kind) -> (identity, content)` to authorize access. Return text or UTF-8 bytes. Enforce your own allowlist and raise an exception for denied resources. Import paths receive the standard `.kivo` suffix when absent.

`Limits` configures bounded processing. Pass it as `limits=` to processing APIs. Processing failures raise `KivoError` with a code, phase and path. Validation returns ordered diagnostics for invalid data. Formatting supports `standard`, `inline` and `compact`.

JSON Schema pattern matching charges the configured pattern work budget and uses a bounded matching engine. Exhaustion raises `KIVO_RESOURCE`.

For example, select JSON Schema mapping explicitly

```python
from kivo import Limits, read, validate

value, schemas = read("port = 8080", limits=Limits(sourceBytes=2_097_152))
errors = validate(value, schemas, mapping="json-compatible", associations=[
    {"format": "json", "inline": '{"properties":{"port":{"type":"integer"}}}'}
])
```

## Development

```sh
python -m unittest discover -s tests -p "test_*.py"
```

Unicode identifier tables use the pinned Unicode 18.0.0 UCD.
