from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable


@dataclass(frozen=True)
class ToolContract:
    required: frozenset[str]
    allowed: frozenset[str]
    types: Dict[str, str]
    enums: Dict[str, frozenset]


def contracts_from_specs(specs: Iterable[tuple]) -> Dict[str, ToolContract]:
    contracts = {}
    for name, _description, properties, required in specs:
        contracts[name] = ToolContract(
            frozenset(required),
            frozenset(properties),
            {key: schema.get("type", "string") for key, schema in properties.items()},
            {key: frozenset(schema["enum"]) for key, schema in properties.items() if "enum" in schema},
        )
    return contracts


def validate_tool_call(call: Any, specs: Iterable[tuple]):
    """Return a normalized tool call, or None when an LLM plan is invalid.

    This is the trust boundary between an LLM response and deterministic EDA
    execution. Unknown tools/arguments, missing required values, and incorrect
    scalar types are rejected instead of being passed to the session engine.
    """
    if not isinstance(call, dict):
        return None
    name = call.get("intent")
    args = call.get("args", {})
    contracts = contracts_from_specs(specs)
    contract = contracts.get(name)
    if contract is None or not isinstance(args, dict):
        return None
    if not contract.required.issubset(args) or not set(args).issubset(contract.allowed):
        return None
    normalized = {}
    for key, value in args.items():
        expected = contract.types.get(key, "string")
        if value is None and key not in contract.required:
            continue
        if expected == "integer":
            if isinstance(value, bool):
                return None
            try:
                value = int(value)
            except (TypeError, ValueError):
                return None
        elif expected == "number":
            try:
                value = float(value)
            except (TypeError, ValueError):
                return None
        elif expected == "string":
            if not isinstance(value, str) or not value.strip():
                return None
        elif expected == "boolean":
            if not isinstance(value, bool):
                return None
        if key in contract.enums and value not in contract.enums[key]:
            return None
        normalized[key] = value
    return {"intent": name, "args": normalized, "planner": "llm-validated"}
