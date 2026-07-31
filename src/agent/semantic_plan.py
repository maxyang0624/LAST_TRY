from __future__ import annotations

from pathlib import Path
from typing import Any


# These operations return the same direct-load set; the difference is only how
# much of that set is formatted in the response.  Treat them as semantically
# compatible when their referenced point is identical.
_DIRECT_FANOUT_INTENTS = {
    "direct_fanout",
    "gate_drives_count",
    "gate_successors",
}


def _clean_args(args: Any) -> dict:
    if not isinstance(args, dict):
        return {}
    return {key: value for key, value in args.items() if value is not None}


def _canonical(plan: dict | None) -> tuple[str | None, dict]:
    if not isinstance(plan, dict):
        return None, {}
    name = plan.get("intent")
    args = _clean_args(plan.get("args"))

    if name in _DIRECT_FANOUT_INTENTS:
        point = args.get("point", args.get("gate"))
        return "direct_fanout", ({"point": point} if point is not None else {})

    # Both names invoke the same depth-restructuring implementation.
    if name == "balance_depth":
        name = "optimize_depth"

    # These are equivalent follow-up queries.
    if name == "last_buffer_added":
        return "last_change", {"kind": "added", "type": "buf"}

    return name, args


def compare_plans(reference: dict | None, proposed: dict | None) -> tuple[bool | None, str]:
    """Compare an LLM tool call with an independent deterministic interpretation.

    True means the operation and all meaningful arguments agree.  False means a
    semantic mismatch that must not be executed.  None means the deterministic
    router could not interpret the prompt, so only schema validation is possible.
    """
    ref_name, ref_args = _canonical(reference)
    got_name, got_args = _canonical(proposed)

    if ref_name in (None, "unsupported"):
        return None, "no deterministic semantic reference"
    if got_name is None:
        return False, "LLM returned no validated tool call"
    if got_name != ref_name:
        return False, f"intent mismatch: expected {ref_name}, got {got_name}"

    if ref_name in {"load_design", "write_design"}:
        ref_path = ref_args.get("path")
        got_path = got_args.get("path")
        if ref_path and got_path and Path(str(ref_path)).name == Path(str(got_path)).name:
            ref_args = {**ref_args, "path": Path(str(ref_path)).name}
            got_args = {**got_args, "path": Path(str(got_path)).name}

    if ref_args != got_args:
        return False, f"argument mismatch: expected {ref_args}, got {got_args}"
    return True, "intent and arguments match"
