from __future__ import annotations

from .transform import optimize_gate_count


def reduce_gate_count(netlist, cone_of=None):
    return optimize_gate_count(netlist, cone_of)

