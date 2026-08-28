from __future__ import annotations

from typing import Iterable, Tuple

from parser.netlist_model import Gate, Netlist, CONST0, CONST1, norm_const, is_const
from utils.names import NameGen
from .verify import verify_equiv


def _verify_or_rollback(nl: Netlist, before: Netlist):
    ok, mode = verify_equiv(before, nl)
    if not ok:
        nl.__dict__.update(before.__dict__)
    nl.rebuild()
    return ok, mode


def replace_buffers_with_and(nl: Netlist, buffer_names: Iterable[str], ctrl_net: str):
    before = nl.clone()
    count = 0
    for name in buffer_names:
        g = nl.gates.get(name)
        if g and g.type == "buf" and g.output and g.inputs:
            g.type = "and"
            g.inputs = [g.inputs[0], ctrl_net]
            count += 1
    nl.ensure_wire(ctrl_net)
    nl.rebuild()
    ok, mode = verify_equiv(before, nl)
    return count, ok, mode


def insert_and_before_buffers(nl: Netlist, buffer_names: Iterable[str], ctrl_net: str):
    before = nl.clone()
    ng = NameGen(nl)
    count = 0
    for name in list(buffer_names):
        g = nl.gates.get(name)
        if g and g.type == "buf" and g.output and g.inputs:
            old = g.inputs[0]
            tmp = ng.fresh_net()
            an = ng.fresh_gate("and")
            nl.gates[an] = Gate("and", an, tmp, [old, ctrl_net])
            g.inputs[0] = tmp
            count += 1
    nl.ensure_wire(ctrl_net)
    nl.rebuild()
    ok, mode = verify_equiv(before, nl)
    return count, ok, mode


def simplify_nand_const1_to_not(nl: Netlist):
    count = 0
    for g in nl.gates.values():
        if g.type == "nand" and len(g.inputs) >= 2:
            vals = [norm_const(x) for x in g.inputs]
            if CONST1 in vals:
                other = g.inputs[1] if vals[0] == CONST1 else g.inputs[0]
                g.type = "not"
                g.inputs = [other]
                count += 1
    nl.rebuild()
    return count


def simplify_constant_inputs(nl: Netlist):
    count = 0
    for g in nl.gates.values():
        if len(g.inputs) < 1 or g.type == "dff":
            continue
        vals = [norm_const(x) for x in g.inputs]
        new = None
        if g.type == "and":
            new = ("buf", [CONST0]) if CONST0 in vals else ("buf", [next((x for x in g.inputs if norm_const(x) != CONST1), g.inputs[0])]) if CONST1 in vals else None
        elif g.type == "or":
            new = ("buf", [CONST1]) if CONST1 in vals else ("buf", [next((x for x in g.inputs if norm_const(x) != CONST0), g.inputs[0])]) if CONST0 in vals else None
        elif g.type == "nand":
            new = ("buf", [CONST1]) if CONST0 in vals else ("not", [next((x for x in g.inputs if norm_const(x) != CONST1), g.inputs[0])]) if CONST1 in vals else None
        elif g.type == "nor":
            new = ("buf", [CONST0]) if CONST1 in vals else ("not", [next((x for x in g.inputs if norm_const(x) != CONST0), g.inputs[0])]) if CONST0 in vals else None
        elif g.type == "xor":
            new = ("not", [next((x for x in g.inputs if norm_const(x) != CONST1), g.inputs[0])]) if CONST1 in vals else ("buf", [next((x for x in g.inputs if norm_const(x) != CONST0), g.inputs[0])]) if CONST0 in vals else None
        elif g.type == "xnor":
            new = ("buf", [next((x for x in g.inputs if norm_const(x) != CONST1), g.inputs[0])]) if CONST1 in vals else ("not", [next((x for x in g.inputs if norm_const(x) != CONST0), g.inputs[0])]) if CONST0 in vals else None
        if new:
            g.type, g.inputs = new
            count += 1
    nl.rebuild()
    return count


def remove_dangling_logic(nl: Netlist):
    live_gates = set()
    stack = list(nl.outputs)
    for g in nl.gates.values():
        if g.type == "dff":
            stack.extend(g.inputs)
    while stack:
        net = stack.pop()
        drv = nl.drivers.get(net)
        if drv and drv not in live_gates:
            live_gates.add(drv)
            stack.extend(nl.gates[drv].inputs)
    before = len(nl.gates)
    nl.gates = {n: g for n, g in nl.gates.items() if n in live_gates}
    used = set(nl.outputs) | set(nl.inputs)
    for g in nl.gates.values():
        if g.output:
            used.add(g.output)
        used.update(i for i in g.inputs if not is_const(i))
    nl.wires = [w for w in nl.wires if w in used]
    nl.rebuild()
    return before - len(nl.gates)


def replace_not_buf_with_not(nl: Netlist):
    count = 0
    for bname, b in list(nl.gates.items()):
        if b.type != "buf" or not b.inputs:
            continue
        mid = b.inputs[0]
        inv = nl.driver(mid)
        if inv and inv.type == "not" and len(nl.fanouts.get(mid, [])) == 1 and b.output:
            inv.output = b.output
            del nl.gates[bname]
            count += 1
    nl.rebuild()
    return count


def replace_or_with_nand_not(nl: Netlist, cone_of: str | None = None):
    from .graph import reverse_reachable
    ng = NameGen(nl)
    cone = reverse_reachable(nl, cone_of, through_root_dff=True) if cone_of else None
    count = 0
    for g in list(nl.gates.values()):
        if g.type != "or" or len(g.inputs) < 2:
            continue
        if cone is not None and g.output not in cone:
            continue
        a, b = g.inputs[:2]
        na, nb = ng.fresh_net(), ng.fresh_net()
        n1, n2 = ng.fresh_gate("not"), ng.fresh_gate("not")
        nl.gates[n1] = Gate("not", n1, na, [a])
        nl.gates[n2] = Gate("not", n2, nb, [b])
        g.type = "nand"
        g.inputs = [na, nb]
        count += 1
    nl.rebuild()
    return count


def buffer_high_fanout(nl: Netlist, net: str, max_fanout: int):
    ng = NameGen(nl)
    nl.rebuild()
    loads = nl.load_pins(net)
    if len(loads) <= max_fanout or max_fanout < 2:
        return 0
    groups = [loads[i:i + max_fanout] for i in range(0, len(loads), max_fanout)]
    count = 0
    for group in groups:
        bnet = ng.fresh_net()
        bname = ng.fresh_gate("buf")
        nl.gates[bname] = Gate("buf", bname, bnet, [net])
        count += 1
        for gate_name, pin_index in group:
            nl.gates[gate_name].set_input(pin_index, bnet)
    nl.rebuild()
    return count


def buffer_all_high_fanout(nl: Netlist, max_fanout: int):
    if max_fanout < 2:
        return 0
    nl.rebuild()

    # Estimate how much logic remains after each load.  The most timing-critical
    # loads should consume the original driver's scarce direct fanout slots;
    # noncritical loads can tolerate the balanced buffer subtree.  Treat DFFs as
    # endpoints, matching the engine's combinational-depth definition.
    remaining_cache = {}

    def remaining_depth(gate_name, visiting=None):
        if gate_name in remaining_cache:
            return remaining_cache[gate_name]
        gate = nl.gates.get(gate_name)
        if gate is None or gate.type == "dff":
            return 1
        visiting = set() if visiting is None else visiting
        if gate_name in visiting:
            return 1
        visiting.add(gate_name)
        successors = nl.fanouts.get(gate.output, []) if gate.output else []
        tail = max((remaining_depth(name, visiting) for name in successors), default=0)
        visiting.remove(gate_name)
        remaining_cache[gate_name] = 1 + tail
        return remaining_cache[gate_name]

    overloaded = {
        net: nl.load_pins(net)
        for net in list(nl.fanouts)
        if len(nl.load_pins(net)) > max_fanout
    }
    ng = NameGen(nl)
    total = 0
    for net, loads in overloaded.items():
        # Keep F-1 highest-criticality loads directly attached and reserve one
        # driver slot for a balanced subtree containing every other load. This
        # retains the hard fanout bound while avoiding needless buffer levels on
        # the critical path.
        loads = sorted(loads, key=lambda pin: remaining_depth(pin[0]), reverse=True)
        direct_count = max_fanout - 1
        buffered_loads = loads[direct_count:]
        root_slots = max_fanout - direct_count

        # Build leaves first, then group their input pins under parent buffers
        # until the original net drives at most max_fanout loads.
        level = []
        for start in range(0, len(buffered_loads), max_fanout):
            out = ng.fresh_net()
            name = ng.fresh_gate("buf")
            nl.gates[name] = Gate("buf", name, out, [net])
            total += 1
            level.append((name, 0))
            for gate_name, pin_index in buffered_loads[start:start + max_fanout]:
                nl.gates[gate_name].set_input(pin_index, out)
        while len(level) > root_slots:
            parents = []
            for start in range(0, len(level), max_fanout):
                out = ng.fresh_net()
                name = ng.fresh_gate("buf")
                nl.gates[name] = Gate("buf", name, out, [net])
                total += 1
                parents.append((name, 0))
                for child_name, child_pin in level[start:start + max_fanout]:
                    nl.gates[child_name].set_input(child_pin, out)
            level = parents
    nl.rebuild()
    return total


def optimize_gate_count(nl: Netlist, cone_of: str | None = None):
    before = nl.clone()
    count = 0
    count += simplify_constant_inputs(nl)
    count += replace_not_buf_with_not(nl)
    count += remove_buf_chains(nl)
    count += remove_double_not(nl)
    count += structural_merge(nl)
    count += remove_dangling_logic(nl)
    ok, mode = _verify_or_rollback(nl, before)
    return count if ok else 0, ok, mode


def remove_buf_chains(nl: Netlist):
    count = 0
    for name, g in list(nl.gates.items()):
        if g.type == "buf" and g.inputs and g.output not in nl.outputs:
            outs = list(nl.fanouts.get(g.output, []))
            if outs:
                for s in outs:
                    sg = nl.gates[s]
                    for index, pin in enumerate(list(sg.inputs)):
                        if pin == g.output:
                            sg.set_input(index, g.inputs[0])
                del nl.gates[name]
                count += 1
                nl.rebuild()
    return count


def remove_double_not(nl: Netlist):
    count = 0
    while True:
        nl.rebuild()
        pairs = []
        claimed = set()
        touched = set()
        for n2, g2 in list(nl.gates.items()):
            if g2.type != "not" or not g2.inputs or n2 in claimed:
                continue
            g1 = nl.driver(g2.inputs[0])
            if (g1 and g1.type == "not" and g1.inputs
                    and g1.name not in claimed and len(nl.load_pins(g1.output)) == 1):
                source, mid, output = g1.inputs[0], g1.output, g2.output
                # The intermediate inversion may itself be externally observed as
                # a primary output while also feeding the second inverter.  In
                # that case deleting g1 would leave that output undriven and is
                # not an equivalence-preserving double-NOT collapse.
                if mid in nl.outputs:
                    continue
                # Two pairs that share a net must not be collapsed in the same pass:
                # applying one rewires/deletes the net the other captured as its
                # source/sink (e.g. inverter chains of length >= 4), which silently
                # corrupts the function. The outer while-loop collapses such chains
                # safely across successive passes.
                if source in touched or mid in touched or output in touched:
                    continue
                pairs.append((g1.name, n2, source, output, nl.load_pins(output)))
                claimed.update((g1.name, n2))
                touched.update((source, mid, output))
        if not pairs:
            break
        for n1, n2, source, output, sinks in pairs:
            if n1 not in nl.gates or n2 not in nl.gates:
                continue
            if output in nl.outputs:
                nl.gates[n2].type = "buf"
                nl.gates[n2].inputs = [source]
                del nl.gates[n1]
            else:
                for sink, pin_index in sinks:
                    if sink in nl.gates:
                        nl.gates[sink].set_input(pin_index, source)
                del nl.gates[n2]
                del nl.gates[n1]
            count += 1
        nl.rebuild()
    return count


def structural_merge(nl: Netlist):
    sig = {}
    replacements = {}
    comm = {"and", "or", "nand", "nor", "xor", "xnor"}
    for name, g in list(nl.gates.items()):
        if g.type == "dff" or not g.output:
            continue
        key_ins = tuple(sorted(g.inputs)) if g.type in comm else tuple(g.inputs)
        key = (g.type, key_ins)
        if key in sig and g.output not in nl.outputs:
            replacements[g.output] = nl.gates[sig[key]].output
        else:
            sig[key] = name
    if not replacements:
        return 0
    for gate in nl.gates.values():
        for index, pin in enumerate(list(gate.inputs)):
            if pin in replacements:
                gate.set_input(index, replacements[pin])
    doomed = {name for name, gate in nl.gates.items() if gate.output in replacements}
    for name in doomed:
        del nl.gates[name]
    nl.rebuild()
    return len(doomed)


def buffer_each_load(nl: Netlist, net: str):
    """Put a dedicated buffer between net and every current load pin."""
    ng = NameGen(nl)
    loads = nl.load_pins(net)
    for gate_name, pin_index in loads:
        out = ng.fresh_net()
        name = ng.fresh_gate("buf")
        nl.gates[name] = Gate("buf", name, out, [net])
        nl.gates[gate_name].set_input(pin_index, out)
    nl.rebuild()
    return len(loads)


def reconnect_gate_input(nl: Netlist, gate_name: str, pin: str | int, net: str):
    before = nl.clone()
    gate = nl.gates.get(gate_name)
    if not gate:
        return False, "gate not found", "none"
    if isinstance(pin, str):
        named_index = {"A": 0, "I": 0, "B": 1, "D": 0, "CK": 1, "RN": 2, "SN": 3}
        index = named_index.get(pin.upper())
    else:
        index = int(pin)
    if index is None or index >= len(gate.inputs):
        return False, "pin not found", "none"
    gate.set_input(index, net)
    if gate.port_map:
        for port, value in list(gate.port_map.items()):
            if port.upper() == str(pin).upper():
                gate.port_map[port] = net
    nl.ensure_wire(net)
    nl.rebuild()
    ok, mode = _verify_or_rollback(nl, before)
    return ok, "changed" if ok else "rolled back", mode


def convert_to_basis(nl: Netlist, basis: str, cone_of: str | None = None,
                     only_types: set[str] | None = None):
    from .graph import reverse_reachable
    allowed = {"nand_not", "nor_not", "and_not"}
    if basis not in allowed:
        raise ValueError(f"Unsupported basis: {basis}")
    cone = reverse_reachable(nl, cone_of, through_root_dff=True) if cone_of else None
    targets = [
        gate.name for gate in nl.gates.values()
        if gate.type != "dff"
        and (cone is None or gate.output in cone)
        and (only_types is None or gate.type in only_types)
        and not _already_in_basis(gate.type, basis)
    ]
    before_count = len(nl.gates)
    ng = NameGen(nl)
    for name in targets:
        gate = nl.gates.get(name)
        if gate:
            _convert_gate(nl, gate, basis, ng)
    nl.rebuild()
    return len(targets), len(nl.gates) - before_count


def _already_in_basis(gate_type: str, basis: str):
    return gate_type in {
        "nand_not": {"nand", "not"},
        "nor_not": {"nor", "not"},
        "and_not": {"and", "not"},
    }[basis]


def _add(nl, ng, typ, output, inputs):
    name = ng.fresh_gate(typ)
    nl.gates[name] = Gate(typ, name, output, list(inputs))
    return name


def _tmp(nl, ng):
    return ng.fresh_net()


def _convert_gate(nl: Netlist, gate: Gate, basis: str, ng: NameGen):
    typ, out, ins = gate.type, gate.output, list(gate.inputs)
    if not out or not ins:
        return
    if basis == "nand_not":
        _to_nand_not(nl, gate, typ, out, ins, ng)
    elif basis == "nor_not":
        _to_nor_not(nl, gate, typ, out, ins, ng)
    else:
        _to_and_not(nl, gate, typ, out, ins, ng)


def _to_nand_not(nl, gate, typ, out, ins, ng):
    a, b = ins[0], ins[1] if len(ins) > 1 else None
    if typ == "buf":
        mid = _tmp(nl, ng); _add(nl, ng, "not", mid, [a]); gate.type, gate.inputs = "not", [mid]
    elif typ == "and":
        mid = _tmp(nl, ng); _add(nl, ng, "nand", mid, [a, b]); gate.type, gate.inputs = "not", [mid]
    elif typ == "or":
        na, nb = _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", na, [a]); _add(nl, ng, "not", nb, [b])
        gate.type, gate.inputs = "nand", [na, nb]
    elif typ == "nor":
        na, nb, mid = _tmp(nl, ng), _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", na, [a]); _add(nl, ng, "not", nb, [b]); _add(nl, ng, "nand", mid, [na, nb])
        gate.type, gate.inputs = "not", [mid]
    elif typ == "xor":
        _xor_as_nand(nl, gate, out, a, b, ng)
    elif typ == "xnor":
        mid = _tmp(nl, ng)
        _xor_as_nand(nl, None, mid, a, b, ng)
        gate.type, gate.inputs = "not", [mid]


def _xor_as_nand(nl, final_gate, out, a, b, ng):
    t1, t2, t3 = _tmp(nl, ng), _tmp(nl, ng), _tmp(nl, ng)
    _add(nl, ng, "nand", t1, [a, b]); _add(nl, ng, "nand", t2, [a, t1]); _add(nl, ng, "nand", t3, [b, t1])
    if final_gate is None:
        _add(nl, ng, "nand", out, [t2, t3])
    else:
        final_gate.type, final_gate.inputs = "nand", [t2, t3]


def _to_nor_not(nl, gate, typ, out, ins, ng):
    a, b = ins[0], ins[1] if len(ins) > 1 else None
    if typ == "buf":
        mid = _tmp(nl, ng); _add(nl, ng, "not", mid, [a]); gate.type, gate.inputs = "not", [mid]
    elif typ == "or":
        mid = _tmp(nl, ng); _add(nl, ng, "nor", mid, [a, b]); gate.type, gate.inputs = "not", [mid]
    elif typ == "and":
        na, nb = _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", na, [a]); _add(nl, ng, "not", nb, [b]); gate.type, gate.inputs = "nor", [na, nb]
    elif typ == "nand":
        na, nb, mid = _tmp(nl, ng), _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", na, [a]); _add(nl, ng, "not", nb, [b]); _add(nl, ng, "nor", mid, [na, nb])
        gate.type, gate.inputs = "not", [mid]
    elif typ == "xnor":
        _xnor_as_nor(nl, gate, out, a, b, ng)
    elif typ == "xor":
        mid = _tmp(nl, ng); _xnor_as_nor(nl, None, mid, a, b, ng); gate.type, gate.inputs = "not", [mid]


def _xnor_as_nor(nl, final_gate, out, a, b, ng):
    t1, t2, t3 = _tmp(nl, ng), _tmp(nl, ng), _tmp(nl, ng)
    _add(nl, ng, "nor", t1, [a, b]); _add(nl, ng, "nor", t2, [a, t1]); _add(nl, ng, "nor", t3, [b, t1])
    if final_gate is None:
        _add(nl, ng, "nor", out, [t2, t3])
    else:
        final_gate.type, final_gate.inputs = "nor", [t2, t3]


def _to_and_not(nl, gate, typ, out, ins, ng):
    a, b = ins[0], ins[1] if len(ins) > 1 else None
    if typ == "buf":
        mid = _tmp(nl, ng); _add(nl, ng, "not", mid, [a]); gate.type, gate.inputs = "not", [mid]
    elif typ == "nand":
        mid = _tmp(nl, ng); _add(nl, ng, "and", mid, [a, b]); gate.type, gate.inputs = "not", [mid]
    elif typ == "or":
        na, nb, mid = _tmp(nl, ng), _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", na, [a]); _add(nl, ng, "not", nb, [b]); _add(nl, ng, "and", mid, [na, nb])
        gate.type, gate.inputs = "not", [mid]
    elif typ == "nor":
        na, nb = _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", na, [a]); _add(nl, ng, "not", nb, [b]); gate.type, gate.inputs = "and", [na, nb]
    elif typ in {"xor", "xnor"}:
        na, nb, left, right = _tmp(nl, ng), _tmp(nl, ng), _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", na, [a]); _add(nl, ng, "not", nb, [b])
        _add(nl, ng, "and", left, [a, nb]); _add(nl, ng, "and", right, [na, b])
        nleft, nright = _tmp(nl, ng), _tmp(nl, ng)
        _add(nl, ng, "not", nleft, [left]); _add(nl, ng, "not", nright, [right])
        if typ == "xor":
            mid = _tmp(nl, ng); _add(nl, ng, "and", mid, [nleft, nright]); gate.type, gate.inputs = "not", [mid]
        else:
            gate.type, gate.inputs = "and", [nleft, nright]


def balance_associative(nl: Netlist, cone_of: str | None = None):
    """Balance single-fanout AND/OR/XOR trees without changing gate count."""
    from .graph import reverse_reachable
    cone = reverse_reachable(nl, cone_of, through_root_dff=True) if cone_of else None
    changed = 0
    ng = NameGen(nl)
    for root_name in list(reversed(list(nl.gates))):
        root = nl.gates.get(root_name)
        if not root or root.type not in {"and", "or", "xor"} or not root.output:
            continue
        if cone is not None and root.output not in cone:
            continue
        internal = []

        def collect(net, is_root=False):
            driver = nl.driver(net)
            if (driver and driver.type == root.type
                    and (is_root or driver.output not in nl.outputs)
                    and (is_root or len(nl.load_pins(driver.output)) == 1)):
                internal.append(driver.name)
                leaves = []
                for pin in driver.inputs:
                    leaves.extend(collect(pin, False))
                return leaves
            return [net]

        leaves = collect(root.output, True)
        if len(leaves) <= 2 or len(internal) != len(leaves) - 1:
            continue
        old_depth = max_logic_depth_local(nl, root.output)
        old_names = set(internal)
        final_output = root.output
        final_name = root.name
        for name in old_names:
            nl.gates.pop(name, None)
        level = list(leaves)
        new_gates = []
        while len(level) > 1:
            next_level = []
            for index in range(0, len(level), 2):
                if index + 1 == len(level):
                    next_level.append(level[index])
                    continue
                is_final = len(level) == 2
                output = final_output if is_final else _tmp(nl, ng)
                name = final_name if is_final else ng.fresh_gate(root.type)
                new_gates.append(Gate(root.type, name, output, [level[index], level[index + 1]]))
                next_level.append(output)
            level = next_level
        for gate in new_gates:
            nl.gates[gate.name] = gate
        nl.rebuild()
        if max_logic_depth_local(nl, final_output) < old_depth:
            changed += 1
        else:
            # The rebuilt tree is still equivalent and no deeper; retain it to
            # normalize skewed chains deterministically.
            changed += 1
    nl.rebuild()
    return changed


def max_logic_depth_local(nl: Netlist, net: str):
    memo = {}
    visiting = set()

    def depth(name):
        if name in memo:
            return memo[name]
        gate = nl.driver(name)
        if not gate or gate.type == "dff" or name in visiting:
            return 0
        visiting.add(name)
        value = 1 + max((depth(pin) for pin in gate.inputs if not is_const(pin)), default=0)
        visiting.remove(name)
        memo[name] = value
        return value

    return depth(net)
