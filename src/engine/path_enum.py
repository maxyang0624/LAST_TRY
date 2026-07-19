from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from .graph import reverse_reachable, succ_nets
from parser.netlist_model import Netlist


def exists_path(nl: Netlist, src: str, dst: str, avoid: str | None = None, stop_at_dff: bool = True) -> bool:
    if avoid and src == avoid:
        return False
    stack = [src]
    seen = {src}
    while stack:
        n = stack.pop()
        if n == dst:
            return True
        for m in succ_nets(nl, n, stop_at_dff):
            if avoid and m == avoid:
                continue
            if m not in seen:
                seen.add(m)
                stack.append(m)
    return False


def all_paths_pass_through(nl: Netlist, src: str, dst: str, must: str) -> bool:
    return exists_path(nl, src, dst) and not exists_path(nl, src, dst, avoid=must)


def iter_paths(nl: Netlist, src: str, dst: str):
    """Yield each simple combinational path from src to dst as a tuple of nets.

    Streaming/generator form: memory stays O(path length x open branches), so
    callers can write very large enumerations straight to disk without ever
    holding the full path set in memory (the previous list-building version
    would OOM / time out on large netlists)."""
    can_reach_dst = reverse_reachable(nl, dst, True)
    if src not in can_reach_dst:
        return

    def viable_successors(net: str):
        return (nxt for nxt in succ_nets(nl, net, True) if nxt in can_reach_dst)

    path = [src]
    in_path = {src}
    stack = [iter(viable_successors(src))]
    while stack:
        try:
            nxt = next(stack[-1])
        except StopIteration:
            stack.pop()
            if len(path) > 1:
                in_path.remove(path.pop())
            continue
        if nxt in in_path:
            continue
        path.append(nxt)
        in_path.add(nxt)
        if nxt == dst:
            yield tuple(path)
            in_path.remove(path.pop())
        else:
            stack.append(iter(viable_successors(nxt)))


def enumerate_paths(nl: Netlist, src: str, dst: str, limit: int | None = None) -> List[List[str]]:
    paths: List[List[str]] = []
    for p in iter_paths(nl, src, dst):
        paths.append(list(p))
        if limit and len(paths) > limit:
            break
    return paths


def write_paths(paths: List[List[str]], path: Path) -> None:
    path.write_text("\n".join(" -> ".join(p) for p in paths) + ("\n" if paths else ""))


def iter_register_paths(nl: Netlist):
    """Yield (source_dff, destination_dff, net_path) combinational paths."""
    starts = [(g.name, g.output) for g in nl.gates.values() if g.type == "dff" and g.output]
    endpoints = {}
    for gate in nl.gates.values():
        if gate.type == "dff":
            data = gate.port_map.get("D") or (gate.inputs[0] if gate.inputs else None)
            if data:
                endpoints.setdefault(data, []).append(gate.name)
    for source_gate, source_net in starts:
        stack = [(source_net, (source_net,))]
        while stack:
            net, path = stack.pop()
            for destination_gate in endpoints.get(net, []):
                yield source_gate, destination_gate, path
            for nxt in succ_nets(nl, net, True):
                if nxt not in path:
                    stack.append((nxt, path + (nxt,)))
