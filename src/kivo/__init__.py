"""Public native Kivo API."""

from dataclasses import dataclass

from .formatting import format_source
from .model import Limits, Value, canonical, envelope, validate_value
from .resolve import resolve
from .syntax import KivoError
from .validation import validate_document

__all__ = [
    "Value",
    "Limits",
    "KivoError",
    "Source",
    "read",
    "resolve_source",
    "validate",
    "validate_value",
    "canonical",
    "envelope",
    "format_source",
    "parse_source",
]


@dataclass(frozen=True)
class Source:
    """Syntax-checked source, with no resource access performed."""

    text: str | bytes
    limits: Limits


def read(source, **options):
    """Return the resolved native value and its declared schema associations."""
    return resolve(source, **options)


def parse_source(source, limits=Limits()):
    """Check syntax without resolving references or accessing resources."""
    from .resolve import parse

    parse(source, limits)
    return Source(source if isinstance(source, str) else bytes(source), limits)


def resolve_source(source: Source, **options):
    """Resolve a parsed source with explicit resource authority."""
    options.setdefault("limits", source.limits)
    return resolve(source.text, **options)


def validate(
    value,
    schemas=(),
    *,
    associations=(),
    limits=Limits(),
    resolver=None,
    identity="<input>",
    mapping=None,
):
    """Return ordered validation diagnostics. Processing errors raise KivoError."""
    return validate_document(
        value, schemas, associations, limits, resolver, identity, mapping
    )
