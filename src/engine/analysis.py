from __future__ import annotations

from collections import Counter, deque
from typing import Optional

from .graph import reachable, reverse_reachable
from .path_enum import all_paths_pass_through, enumerate_paths, exists_path
from .const_prop import constant_propagation, is_signal_always_const
from parser.netlist_model import Netlist, is_const, norm_const


def find_gates(nl: Netlist, type: str | None = None, name_contains: str | None = None, cone_of: str | None = None):
    gates = list(nl.gates.values())
    if type:
        gates = [g for g in gates if g.type == type.lower()]
    if name_contains:
        gates = [g for g in gates if name_contains in g.name]
    if cone_of:
        nets = reverse_reachable(nl, cone_of, through_root_dff=True)
        gates = [g for g in gates if g.output in nets]
    return gates


def gate_type_counts(nl: Netlist):
    return Counter(g.type for g in nl.gates.values())


def fanin_cone(nl: Netlist, net: str, stop_at_dff: bool = True):
    return reverse_reachable(nl, net, stop_at_dff, through_root_dff=True)


def fanout_cone(nl: Netlist, net: str, stop_at_dff: bool = True):
    return reachable(nl, net, stop_at_dff)


def primary_outputs_with_cone_size_gt(nl: Netlist, k: int):
    return [(o, len(fanin_cone(nl, o))) for o in nl.outputs if len(fanin_cone(nl, o)) > k]


def max_logic_depth(nl: Netlist, src: str | None = None, dst: str | None = None, stop_at_dff: bool = True) -> int:
    src = nl.resolve_net(src) if src else None
    dst = nl.resolve_net(dst) if dst else None
    depths, _ = depth_map(nl, {src} if src else None, stop_at_dff)
    targets = [dst] if dst else list(nl.outputs) + [
        data for gate in nl.gates.values() if gate.type == "dff"
        for data in [dff_data_net(gate)] if data
    ]
    return max((depths.get(t, -10**9) for t in targets if t), default=0, ) if any(
        depths.get(t, -10**9) >= 0 for t in targets if t
    ) else 0


def depth_map(nl: Netlist, sources: set[str] | None = None, stop_at_dff: bool = True):
    """Return combinational gate depth and one predecessor gate per net."""
    neg = -10**9
    depth = {n: (0 if sources is None or n in sources else neg) for n in nl.inputs}
    for gate in nl.gates.values():
        if gate.type == "dff" and gate.output:
            depth[gate.output] = 0 if sources is None or gate.output in sources else neg
    if sources:
        for net in sources:
            depth[net] = 0
    indegree = {}
    for gate in nl.gates.values():
        if stop_at_dff and gate.type == "dff":
            continue
        indegree[gate.name] = sum(
            1 for pin in gate.inputs
            if (nl.driver(pin) is not None and nl.driver(pin).type != "dff")
        )
    queue = deque(name for name, degree in indegree.items() if degree == 0)
    predecessor = {}
    while queue:
        name = queue.popleft()
        gate = nl.gates[name]
        candidates = [(depth.get(pin, neg), pin) for pin in gate.inputs if not is_const(pin)]
        best, best_pin = max(candidates, default=(0 if sources is None else neg, None))
        if gate.output:
            depth[gate.output] = best + 1 if best > neg // 2 else neg
            if best_pin is not None:
                predecessor[gate.output] = best_pin
            for sink in nl.fanouts.get(gate.output, []):
                if sink in indegree:
                    indegree[sink] -= 1
                    if indegree[sink] == 0:
                        queue.append(sink)
    return depth, predecessor


def deepest_output_bit(nl: Netlist, by: str = "depth", among=None):
    """The winning output as (name, depth, cone size).

    "Deepest cone" and "largest cone" are different questions -- one ranks by
    logic levels, the other by how many nets the cone holds -- so the caller says
    which. `among` restricts the comparison to the outputs a request named."""
    outputs = [o for o in (among or nl.outputs) if o in nl.outputs] or list(nl.outputs)
    vals = [(o, max_logic_depth(nl, dst=o), len(fanin_cone(nl, o))) for o in outputs]
    if not vals:
        return (None, 0, 0)
    key = ((lambda x: (x[2], x[1], x[0])) if by == "cone" else (lambda x: (x[1], x[2], x[0])))
    return max(vals, key=key)


def gate_type_counts_in_cone(nl: Netlist, net: str):
    cone = fanin_cone(nl, net)
    return Counter(g.type for g in nl.gates.values() if g.output in cone)


def gates_in_fanin(nl: Netlist, net: str):
    cone = fanin_cone(nl, net)
    return [g for g in nl.gates.values() if g.output in cone]


def shared_fanin_gates(nl: Netlist, a: str, b: str):
    common = fanin_cone(nl, a) & fanin_cone(nl, b)
    return [g for g in nl.gates.values() if g.output in common]


def direct_fanout_gates(nl: Netlist, point: str):
    net = nl.resolve_net(point)
    return list(nl.fanouts.get(net, [])) if net else []


def highest_fanout_input(nl: Netlist):
    values = [(net, len(nl.load_pins(net))) for net in nl.inputs]
    return max(values, key=lambda item: (item[1], item[0])) if values else (None, 0)


def outputs_with_depth_gt(nl: Netlist, threshold: int):
    depths, _ = depth_map(nl)
    return [(net, depths.get(net, 0)) for net in nl.outputs if depths.get(net, 0) > threshold]


def outputs_with_cone_size_gt(nl: Netlist, threshold: int):
    """Primary outputs whose fan-in logic cone contains more than `threshold`
    gates (gate count, per the spec example), DFF.Q treated as a boundary."""
    rows = []
    for out in nl.outputs:
        cone = fanin_cone(nl, out)
        gates = sum(1 for g in nl.gates.values() if g.output in cone)
        if gates > threshold:
            rows.append((out, gates))
    return rows


def dff_data_net(gate):
    return gate.port_map.get("D") or (gate.inputs[0] if gate.inputs else None)


def dff_clock_net(gate):
    return gate.port_map.get("CK") or (gate.inputs[1] if len(gate.inputs) > 1 else None)


def max_depth_to_dff_d(nl: Netlist):
    depths, _ = depth_map(nl)
    rows = []
    for gate in nl.gates.values():
        if gate.type == "dff":
            data = dff_data_net(gate)
            if data:
                rows.append((gate.name, data, depths.get(data, 0)))
    return max(rows, key=lambda row: (row[2], row[0])) if rows else (None, None, 0)


def max_register_depth(nl: Netlist):
    q_sources = {g.output for g in nl.gates.values() if g.type == "dff" and g.output}
    depths, _ = depth_map(nl, q_sources)
    rows = []
    for gate in nl.gates.values():
        if gate.type == "dff":
            data = dff_data_net(gate)
            if data and depths.get(data, -1) >= 0:
                rows.append((gate.name, data, depths[data]))
    return max(rows, key=lambda row: (row[2], row[0])) if rows else (None, None, 0)


def gate_on_max_depth_path(nl: Netlist, gate_name: str):
    gate = nl.gates.get(gate_name)
    if not gate or gate.type == "dff" or not gate.output:
        return False
    depths, _ = depth_map(nl)
    maximum = max((depths.get(o, 0) for o in nl.outputs), default=0)
    reverse_depth = _depth_to_outputs(nl)
    return depths.get(gate.output, -1) + reverse_depth.get(gate.output, -1) == maximum


def _depth_to_outputs(nl: Netlist):
    memo = {}
    visiting = set()

    def visit(net):
        if net in memo:
            return memo[net]
        if net in visiting:
            return -10**9
        visiting.add(net)
        best = 0 if net in nl.outputs else -10**9
        for sink_name in nl.fanouts.get(net, []):
            sink = nl.gates[sink_name]
            if sink.type != "dff" and sink.output:
                child = visit(sink.output)
                if child > -10**8:
                    best = max(best, 1 + child)
        visiting.remove(net)
        memo[net] = best
        return best

    for net in nl.all_nets():
        visit(net)
    return memo


def direct_pi_po_paths(nl: Netlist):
    return sorted(set(nl.inputs) & set(nl.outputs))


def articulation_nets(nl: Netlist, src: str, dst: str):
    from .path_enum import exists_path
    src = nl.resolve_net(src) or src
    dst = nl.resolve_net(dst) or dst
    if not exists_path(nl, src, dst):
        return []
    candidates = (fanout_cone(nl, src) & fanin_cone(nl, dst)) - {src, dst}
    return sorted(net for net in candidates if not exists_path(nl, src, dst, avoid=net))


def is_cut_between_any_io(nl: Netlist, point: str):
    from .path_enum import exists_path
    net = nl.resolve_net(point) or point
    upstream = [i for i in nl.inputs if exists_path(nl, i, net)]
    downstream = [o for o in nl.outputs if exists_path(nl, net, o)]
    for src in upstream:
        for dst in downstream:
            if exists_path(nl, src, dst) and not exists_path(nl, src, dst, avoid=net):
                return True, src, dst
    return False, None, None


def boolean_expression(nl: Netlist, net: str, max_chars: int = 200000):
    memo = {}
    visiting = set()
    symbols = {
        "and": "&", "or": "|", "xor": "^",
        "nand": "&", "nor": "|", "xnor": "^",
    }

    def build(name):
        if name in memo:
            return memo[name]
        if name in visiting:
            return name
        gate = nl.driver(name)
        if not gate or gate.type == "dff" or is_const(name):
            return name
        visiting.add(name)
        args = [build(pin) for pin in gate.inputs]
        if gate.type == "buf":
            expr = args[0]
        elif gate.type == "not":
            expr = f"~({args[0]})"
        else:
            body = f" {symbols[gate.type]} ".join(f"({arg})" for arg in args)
            expr = f"~({body})" if gate.type in {"nand", "nor", "xnor"} else f"({body})"
        visiting.remove(name)
        if len(expr) > max_chars:
            expr = f"<{name}: expression exceeds {max_chars} characters>"
        memo[name] = expr
        return expr

    return build(net)


def dffs_same_clock_domain(nl: Netlist, dff1: str, dff2: str) -> bool:
    g1, g2 = nl.gates.get(dff1), nl.gates.get(dff2)
    if not g1 or not g2 or g1.type != "dff" or g2.type != "dff":
        return False
    c1 = g1.port_map.get("CK") or (g1.inputs[1] if len(g1.inputs) > 1 else None)
    c2 = g2.port_map.get("CK") or (g2.inputs[1] if len(g2.inputs) > 1 else None)
    return c1 is not None and c1 == c2


def list_gates_with_constant_input(nl: Netlist, type: str | None = None, const_val: str | None = None):
    c = norm_const(const_val) if const_val else None
    out = []
    for g in nl.gates.values():
        if type and g.type != type.lower():
            continue
        if any(norm_const(i) in {"1'b0", "1'b1"} and (not c or norm_const(i) == c) for i in g.inputs):
            out.append(g)
    return out
