from __future__ import annotations

import random
from typing import Dict

from .const_prop import eval_gate
from parser.netlist_model import CONST0, CONST1, Netlist, is_const, norm_const


def simulate_bits(nl: Netlist, assignments: Dict[str, int], width: int, initial_dff_zero=False):
    mask = (1 << width) - 1
    vals = dict(assignments)
    vals.update({CONST0: 0, CONST1: mask, "0": 0, "1": mask})
    for gate in nl.gates.values():
        if gate.type == "dff" and gate.output:
            vals.setdefault(gate.output, 0 if initial_dff_zero else assignments.get(gate.output, 0))
    from collections import defaultdict, deque
    pending = {}
    waiters = defaultdict(list)
    for name, gate in nl.gates.items():
        if gate.type == "dff" or not gate.output:
            continue
        missing = [pin for pin in gate.inputs if pin not in vals]
        pending[name] = len(missing)
        for pin in missing:
            waiters[pin].append(name)
    queue = deque(name for name, count in pending.items() if count == 0)
    while queue:
        name = queue.popleft()
        gate = nl.gates[name]
        ins = [vals[pin] for pin in gate.inputs]
        if gate.type == "buf": out = ins[0]
        elif gate.type == "not": out = ~ins[0]
        elif gate.type == "and": out = ins[0] & ins[1]
        elif gate.type == "or": out = ins[0] | ins[1]
        elif gate.type == "nand": out = ~(ins[0] & ins[1])
        elif gate.type == "nor": out = ~(ins[0] | ins[1])
        elif gate.type == "xor": out = ins[0] ^ ins[1]
        elif gate.type == "xnor": out = ~(ins[0] ^ ins[1])
        else: out = 0
        vals[gate.output] = out & mask
        for sink in waiters.get(gate.output, []):
            pending[sink] -= 1
            if pending[sink] == 0:
                queue.append(sink)
    return vals


def signatures(nl: Netlist, samples: int = 256, seed: int = 1, initial_dff_zero=False):
    boundaries = list(nl.inputs)
    if not initial_dff_zero:
        boundaries.extend(g.output for g in nl.gates.values() if g.type == "dff" and g.output)
    boundaries = sorted(set(boundaries))
    exact = len(boundaries) <= 16
    if exact:
        width = 1 << len(boundaries)
        assignments = {}
        for index, name in enumerate(boundaries):
            pattern = 0
            for value in range(width):
                if (value >> index) & 1:
                    pattern |= 1 << value
            assignments[name] = pattern
    else:
        width = samples
        rng = random.Random(seed)
        assignments = {name: rng.getrandbits(width) for name in boundaries}
    return simulate_bits(nl, assignments, width, initial_dff_zero), exact, width


def signals_equivalent(nl: Netlist, a: str, b: str):
    vals, exact, _ = signatures(nl)
    if a not in vals or b not in vals:
        return False, "unresolved"
    return vals[a] == vals[b], "exact" if exact else "signature"


def signal_symmetric(nl: Netlist, output: str, a: str, b: str, samples=512):
    boundaries = sorted(set(nl.inputs) | {g.output for g in nl.gates.values() if g.type == "dff" and g.output})
    width = samples
    rng = random.Random(7)
    assignment = {name: rng.getrandbits(width) for name in boundaries}
    normal = simulate_bits(nl, assignment, width)
    swapped = dict(assignment)
    swapped[a], swapped[b] = assignment.get(b, 0), assignment.get(a, 0)
    other = simulate_bits(nl, swapped, width)
    if output not in normal or output not in other:
        return False, "unresolved"
    exact = len(boundaries) <= 16
    if exact:
        vals, _, width = signatures(nl)
        # Exact symmetry is checked separately with exhaustive scalar patterns.
        for mask in range(1 << len(boundaries)):
            scalar = {name: (mask >> i) & 1 for i, name in enumerate(boundaries)}
            one = simulate_bits(nl, scalar, 1)
            scalar[a], scalar[b] = scalar.get(b, 0), scalar.get(a, 0)
            two = simulate_bits(nl, scalar, 1)
            if one.get(output) != two.get(output):
                return False, "exact"
        return True, "exact"
    return normal[output] == other[output], "signature"


def check_property(nl: Netlist, output: str, conditions, relation: str = "only_when",
                   samples: int = 4096):
    """Check a conditional property and return a concrete counterexample if it fails.

    relation 'only_when': output==1  =>  AND(conditions)   (a guard / one-way implication)
    relation 'iff':       output==1 <=>  AND(conditions)

    conditions is a list of (signal, 0|1). Exhaustive (sound + complete) when the
    primary-input boundary is <=16 bits; otherwise it samples and reports a
    'signature' mode. DFF.Q is held at its initial state 0 (contest semantics).

    Returns (holds: bool, counterexample: dict|None, mode: str) or None if a signal
    is unresolved. The counterexample is a real input assignment that violates the
    property (a witness)."""
    boundaries = sorted(nl.inputs)
    exact = len(boundaries) <= 16
    if exact:
        width = 1 << len(boundaries)
        assignment = {}
        for index, name in enumerate(boundaries):
            pattern = 0
            for value in range(width):
                if (value >> index) & 1:
                    pattern |= 1 << value
            assignment[name] = pattern
    else:
        width = samples
        rng = random.Random(1)
        assignment = {name: rng.getrandbits(width) for name in boundaries}
    vals = simulate_bits(nl, assignment, width, initial_dff_zero=True)
    mask = (1 << width) - 1
    if output not in vals:
        return None
    out = vals[output] & mask
    cond = mask
    for signal, value in conditions:
        if signal not in vals and not is_const(signal):
            return None
        column = (mask if norm_const(signal) == CONST1 else 0) if is_const(signal) else (vals[signal] & mask)
        cond &= column if value == 1 else (~column & mask)
    bad = (out ^ cond) & mask if relation == "iff" else out & (~cond & mask)
    if bad == 0:
        return True, None, ("exact" if exact else "signature")
    witness_bit = (bad & -bad).bit_length() - 1
    counterexample = {name: (assignment[name] >> witness_bit) & 1 for name in boundaries}
    return False, counterexample, ("exact" if exact else "signature")


def simulate(nl: Netlist, inputs: Dict[str, int]) -> Dict[str, int]:
    vals = {k: int(v) for k, v in inputs.items()}
    vals[CONST0] = 0
    vals[CONST1] = 1
    vals["0"] = 0
    vals["1"] = 1
    changed = True
    while changed:
        changed = False
        for g in nl.gates.values():
            if not g.output or g.type == "dff":
                continue
            ins = [CONST1 if vals.get(i) == 1 else CONST0 if vals.get(i) == 0 else None for i in g.inputs]
            ev = eval_gate(g.type, ins)
            if ev in (CONST0, CONST1):
                v = 1 if ev == CONST1 else 0
                if vals.get(g.output) != v:
                    vals[g.output] = v
                    changed = True
    return vals


def equivalent_outputs(a: Netlist, b: Netlist, samples: int = 256):
    """Simulation-based equivalence backstop (bit-parallel, single pass).

    Exhaustive (sound and complete) up to 16 primary inputs; above that it packs
    ``samples`` pseudo-random vectors into one word and simulates both designs in a
    single topological pass via ``simulate_bits`` (the same engine ``signatures``
    uses), instead of running one scalar fixpoint per vector. For purely
    combinational designs the exhaustive case is a real proof; for sequential
    designs this is a DFF-init-0 combinational check and the session layer adds a
    formal equivalence proof, so a missed corner case cannot commit a bad edit on the graded
    path."""
    inputs = sorted(set(a.inputs) | set(b.inputs))
    outputs = sorted(set(a.outputs) | set(b.outputs))
    exact = len(inputs) <= 16
    if exact:
        width = 1 << len(inputs)
        assignment = {}
        for index, name in enumerate(inputs):
            pattern = 0
            for value in range(width):
                if (value >> index) & 1:
                    pattern |= 1 << value
            assignment[name] = pattern
    else:
        width = samples
        rng = random.Random(1)
        assignment = {name: rng.getrandbits(width) for name in inputs}
    va = simulate_bits(a, assignment, width, initial_dff_zero=True)
    vb = simulate_bits(b, assignment, width, initial_dff_zero=True)
    for net in outputs:
        if va.get(net, 0) != vb.get(net, 0):
            return False, "exact" if exact else "random"
    return True, "exact" if exact else "random"
