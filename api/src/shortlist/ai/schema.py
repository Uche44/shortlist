"""Turn a Pydantic model into a JSON schema both providers accept in strict mode."""

from __future__ import annotations

import copy
from typing import Any

from pydantic import BaseModel

_DROP = {"title", "default", "examples"}


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Every object gets additionalProperties: false and lists all its properties as required."""
    schema = copy.deepcopy(model.model_json_schema())
    _fix_schema(schema)
    return schema


def _fix_schema(node: Any) -> None:
    if isinstance(node, list):
        for item in node:
            _fix_schema(item)
        return
    if not isinstance(node, dict):
        return
    for key in _DROP & node.keys():
        del node[key]
    if "properties" in node:
        node["additionalProperties"] = False
        node["required"] = list(node["properties"].keys())
        # keys of "properties" are field names, not keywords: only fix their values
        for sub in node["properties"].values():
            _fix_schema(sub)
    for key in ("$defs", "definitions"):
        for sub in node.get(key, {}).values():
            _fix_schema(sub)
    for key in ("items", "anyOf", "allOf", "oneOf"):
        if key in node:
            _fix_schema(node[key])
