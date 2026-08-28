from __future__ import annotations

from collections import deque
from typing import Iterable, List, Optional

from parser.netlist_model import Netlist


def succ_nets(nl: Netlist, net: str, stop_at_dff: bool = True) -> List[str]:
    out = []
    for gname in nl.fanouts.get(net, []):
        g = nl.gates[gname]
        if stop_at_dff and g.type == "dff":
            continue
        if g.output:
            out.append(g.output)
    return out


def pred_nets(nl: Netlist, net: str, stop_at_dff: bool = True) -> List[str]:
    g = nl.driver(net)
    if not g or (stop_at_dff and g.type == "dff"):
        return []
    return list(g.inputs)


def reachable(nl: Netlist, src: str, stop_at_dff: bool = True) -> set[str]:
    seen = {src}
    q = deque([src])
    while q:
        n = q.popleft()
        for m in succ_nets(nl, n, stop_at_dff):
            if m not in seen:
                seen.add(m)
                q.append(m)
    return seen


def cone_seeds(nl: Netlist, root: str, stop_at_dff: bool = True) -> List[str]:
    """Where a traversal for "the cone of <root>" should start.

    A register output has no combinational fan-in, so a cone rooted on one comes
    back holding nothing but the register itself -- yet a request about "the
    cone of output n11[0]" always means the logic that decides that output. Seed
    the walk with the register's data pin too. Registers met deeper in stay
    boundaries, keeping the Q&A rule that DFF.Q behaves as a primary input."""
    driver = nl.driver(root)
    if stop_at_dff and driver is not None and driver.type == "dff":
        data = driver.port_map.get("D") or (driver.inputs[0] if driver.inputs else None)
        if data:
            return [root, data]
    return [root]


def reverse_reachable(nl: Netlist, dst: str, stop_at_dff: bool = True,
                      through_root_dff: bool = False) -> set[str]:
    seeds = cone_seeds(nl, dst, stop_at_dff) if through_root_dff else [dst]
    seen = set(seeds)
    q = deque(seeds)
    while q:
        n = q.popleft()
        for m in pred_nets(nl, n, stop_at_dff):
            if m not in seen:
                seen.add(m)
                q.append(m)
    return seen

