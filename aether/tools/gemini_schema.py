"""Normalize tool JSON schemas for Gemini's function-declaration API.

Two schema shapes that are legal JSON Schema break every Gemini request:

* ``additionalProperties`` — the Gemini API answers ``400 INVALID_ARGUMENT``
  "Unknown name additional_properties" for each declaration that carries it.
* union types such as ``["string", "null"]`` — ``google.genai`` raises
  ``AttributeError: 'list' object has no attribute 'upper'`` while it builds
  ``types.Tool``, before any request leaves the process.

Both failures kill the whole turn for every tool, so translate the schemas at
the provider boundary instead of editing 300+ declarations. The original
registry schemas are never mutated: OpenAI-compatible providers keep the
richer JSON-Schema form.
"""

from __future__ import annotations

from typing import Any

# Keys the Gemini function-declaration schema does not accept.
_GEMINI_REJECTED_KEYS = frozenset({"additionalProperties"})

# JSON-Schema scalar types Gemini's Type enum understands.
_SCALAR_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object"})


def _normalize_node(node: Any) -> Any:
    """Return a Gemini-safe deep copy of one schema node."""
    if isinstance(node, list):
        return [_normalize_node(item) for item in node]
    if not isinstance(node, dict):
        return node

    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key in _GEMINI_REJECTED_KEYS:
            continue
        if key == "type" and isinstance(value, list):
            scalar, nullable = _split_union_type(value)
            cleaned["type"] = scalar
            if nullable:
                cleaned["nullable"] = True
            continue
        cleaned[key] = _normalize_node(value)
    return cleaned


def _split_union_type(types_: list[Any]) -> tuple[str, bool]:
    """Rewrite ``['string', 'null']`` as ``('string', nullable=True)``."""
    scalars = [item for item in types_ if item in _SCALAR_TYPES]
    nullable = any(item == "null" for item in types_)
    return (scalars[0] if scalars else "string"), nullable


def to_gemini(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return Gemini-safe copies of function declarations (input untouched)."""
    return [_normalize_node(schema) for schema in schemas]
