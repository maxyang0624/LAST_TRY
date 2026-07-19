from __future__ import annotations

from typing import Dict, Optional

from parser.netlist_model import CONST0, CONST1, Netlist, norm_const


def inv(v: str) -> str:
    return CONST1 if v == CONST0 else CONST0


def eval_gate(typ: str, vals: list[Optional[str]]) -> Optional[str]:
    if typ == "buf":
        return vals[0] if vals else None
    if typ == "not":
        return inv(vals[0]) if vals and vals[0] in (CONST0, CONST1) else None
    if typ == "and":
        if CONST0 in vals:
            return CONST0
        if vals and all(v == CONST1 for v in vals):
            return CONST1
    if typ == "or":
        if CONST1 in vals:
            return CONST1
        if vals and all(v == CONST0 for v in vals):
            return CONST0
    if typ == "nand":
        if CONST0 in vals:
            return CONST1
        if vals and all(v == CONST1 for v in vals):
            return CONST0
    if typ == "nor":
        if CONST1 in vals:
            return CONST0
        if vals and all(v == CONST0 for v in vals):
            return CONST1
    if typ in ("xor", "xnor") and vals and all(v in (CONST0, CONST1) for v in vals):
        ones = sum(v == CONST1 for v in vals)
        val = CONST1 if ones % 2 else CONST0
        return inv(val) if typ == "xnor" else val
    return None


def constant_propagation(nl: Netlist, initial_dff_zero: bool = False) -> Dict[str, str]:
    known: Dict[str, str] = {CONST0: CONST0, CONST1: CONST1, "0": CONST0, "1": CONST1}
    if initial_dff_zero:
        for g in nl.gates.values():
            if g.type == "dff" and g.output:
                known[g.output] = CONST0
    changed = True
    while changed:
        changed = False
        for g in nl.gates.values():
            if not g.output or g.type == "dff":
                continue
            vals = [known.get(norm_const(i)) for i in g.inputs]
            out = eval_gate(g.type, vals)
            if out and known.get(g.output) != out:
                known[g.output] = out
                changed = True
    return known


def is_signal_always_const(nl: Netlist, net: str, val: str) -> bool:
    return constant_propagation(nl).get(norm_const(net)) == norm_const(val)

