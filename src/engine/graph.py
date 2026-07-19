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


def reverse_reachable(nl: Netlist, dst: str, stop_at_dff: bool = True) -> set[str]:
    seen = {dst}
    q = deque([dst])
    while q:
        n = q.popleft()
        for m in pred_nets(nl, n, stop_at_dff):
            if m not in seen:
                seen.add(m)
                q.append(m)
    return seen

