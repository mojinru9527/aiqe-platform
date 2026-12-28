"""Type-safe access to optional fields in session and tool evidence."""

from typing import Any


def mapping_or_empty(value: object) -> dict[str, Any]:
    # Do not turn a malformed or absent field into a positive observation.
    return value if isinstance(value, dict) else {}


def observed_count(value: object) -> int:
    # The JSON booleans true and false are not event counts.
    return value if type(value) is int and value >= 0 else 0
