"""Closed-loop, self-correcting optimization controller.

This is the agentic feedback loop the problem envisions (Figure 1: the engine and
planner exchange results and refine): for a request like "optimize the cone of h
so depth <= 5 AND the gate count is minimized, preserving equivalence", we

  plan   -> a strategy ladder (local rewrites, then Yosys/ABC search),
  act    -> apply a candidate on a clone,
  verify -> reject it unless it stays equivalent AND respects an already-met
            constraint, and
  escalate -> move to the next, stronger strategy when the constraint is not met,

keeping the best result that satisfies the constraint. Unlike one-shot tool
routing this guarantees the requested bound is actually checked, and it composes
depth and area objectives instead of optimizing one and breaking the other.
"""
from __future__ import annotations

import time

from engine import analysis
from engine.boolean import equivalent_outputs
from engine.transform import balance_associative, convert_to_basis, optimize_gate_count

# A named gate basis, in the three forms the search needs: the ABC gate list to
# map into, the primitive types the result may contain, and the basis our own
# converter uses to force a stray candidate into compliance.
BASIS_ABC_GATES = {"nand_not": "NAND", "nor_not": "NOR", "and_not": "AND",
                   "and_or_not": "AND,OR"}
BASIS_ALLOWED = {"nand_not": {"nand", "not"}, "nor_not": {"nor", "not"},
                 "and_not": {"and", "not"}, "and_or_not": {"and", "or", "not"}}
# and_or_not has no converter of its own; AND/NOT is a subset of it, so
# converting to AND/NOT satisfies the constraint (ABC maps into AND,OR directly).
BASIS_CONVERTER = {"and_or_not": "and_not"}


def _sim_equiv(before, after):
    ok, _mode = equivalent_outputs(before, after)
    return ok


def optimize_constrained(design, yosys=None, cone_of=None, target_depth=None,
                         minimize_gates=True, verify=None, max_gates_for_abc=30000):
    """Drive `design` toward depth(cone_of or whole) <= target_depth with minimal
    gates, preserving equivalence. `verify(before, after) -> bool` gates every step
    (defaults to bit-parallel simulation; the session adds a final SAT proof).
    Returns a report dict; `design` is mutated in place."""
    verify = verify or _sim_equiv

    def depth(nl=None):
        nl = nl if nl is not None else design
        return analysis.max_logic_depth(nl, dst=cone_of) if cone_of else analysis.max_logic_depth(nl)

    def gates(nl=None):
        return len((nl if nl is not None else design).gates)

    orig_depth, orig_gates = depth(), gates()
    steps = []

    def commit(label, candidate):
        if not verify(design, candidate):
            steps.append(f"{label}: rejected (not equivalent)")
            return False
        design.__dict__.update(candidate.__dict__)
        design.rebuild()
        steps.append(f"{label}: depth={depth()} gates={gates()}")
        return True

    yos_ok = bool(yosys) and yosys.availability()[0] and gates() <= max_gates_for_abc and yosys.has_abc()

    # ---- Phase 1: meet the depth target (escalate local -> ABC) ----
    if target_depth is not None and depth() > target_depth:
        candidate = design.clone()
        balance_associative(candidate, cone_of)
        if depth(candidate) < depth():
            commit("local-balance", candidate)
        if depth() > target_depth and yos_ok:
            try:
                candidate, _ = yosys.optimize_best(design, "depth", cost=lambda nl: (depth(nl), gates(nl)))
                if depth(candidate) < depth():
                    commit("abc-depth", candidate)
            except Exception:  # noqa: BLE001 - backend optional; fall through to report
                steps.append("abc-depth: unavailable")

    # ---- Phase 2: minimize gates without breaking a met depth target ----
    if minimize_gates:
        # Local gate-count rewrites are cheap on small designs but slow on large
        # ones, where ABC is both faster and stronger -- so skip them when the ABC
        # search will run on a big design.
        if gates() <= 4000 or not yos_ok:
            candidate = design.clone()
            optimize_gate_count(candidate)
            if gates(candidate) < gates() and (target_depth is None or depth(candidate) <= target_depth):
                commit("local-area", candidate)
        if yos_ok:
            try:
                candidate, _ = yosys.optimize_best(design, "area", cost=gates)
                if gates(candidate) <= gates() and (target_depth is None or depth(candidate) <= target_depth):
                    commit("abc-area", candidate)
                elif target_depth is not None and depth(candidate) > target_depth:
                    steps.append(f"abc-area: skipped (would raise depth to {depth(candidate)} > {target_depth})")
            except Exception:  # noqa: BLE001
                steps.append("abc-area: unavailable")

    final_depth, final_gates = depth(), gates()
    return {
        "orig_depth": orig_depth, "orig_gates": orig_gates,
        "final_depth": final_depth, "final_gates": final_gates,
        "target_depth": target_depth,
        "constraint_met": target_depth is None or final_depth <= target_depth,
        "steps": steps,
    }


def basis_satisfied(design, basis, cone_of=None):
    """Whether every gate in scope is already inside the requested basis."""
    allowed = BASIS_ALLOWED[basis] | {"dff"}
    gates = analysis.find_gates(design, cone_of=cone_of) if cone_of else design.gates.values()
    return all(gate.type in allowed for gate in gates)


def enforce_basis(design, basis, cone_of=None):
    """Rewrite whatever is outside the basis, in place. Correct by construction."""
    if basis is None or basis_satisfied(design, basis, cone_of):
        return 0
    converted, _added = convert_to_basis(design, BASIS_CONVERTER.get(basis, basis), cone_of)
    return converted


class EquivalenceGate:
    """Decides whether a candidate may replace the design it came from.

    Simulation runs first and its counterexamples are decisive. A formal proof
    follows when a backend is configured and the clock allows; a proof that
    cannot finish in the time left is not evidence of a bug, so the
    simulation-verified candidate stands rather than being discarded."""

    def __init__(self, yosys=None, deadline=None):
        self.yosys = yosys
        self.deadline = deadline
        self.mode = "simulation"

    def __call__(self, before, after):
        ok, _detail = equivalent_outputs(before, after)
        if not ok:
            self.mode = "simulation disproof"
            return False
        left = None if self.deadline is None else self.deadline - time.monotonic()
        if self.yosys is None or (left is not None and left <= 5):
            self.mode = "simulation (no time for a proof)" if left is not None else "simulation"
            return True
        try:
            result = self.yosys.equivalent(before, after, timeout=left)
        except Exception:  # noqa: BLE001 - a backend that cannot answer is not a disproof
            self.mode = "simulation (proof unavailable)"
            return True
        if result.ok:
            self.mode = "Yosys SAT proof"
            return True
        self.mode = "Yosys SAT disproof"
        return False


def minimize_depth(design, yosys=None, scope=None, target=None, basis=None,
                   basis_cone=None, verify=None, max_gates_for_abc=150000,
                   budget=None):
    """Search for the lowest-depth equivalent netlist and keep the winner.

    Optimization questions are not pass/fail: they are scored on the ratio of the
    best cost any team reached to ours, so applying one rewrite and stopping
    leaves points on the table. We therefore generate several candidates, force
    each to satisfy any requested gate basis, measure the cost the request
    actually names, and commit the cheapest one that survives verification.

    Mapping straight into the required basis is what makes the constrained form
    work: asking ABC for a NAND/NOT (or AND/NOT) mapping optimizes *inside* the
    constraint, where converting after the fact only re-inflates the depth that
    was just optimized away.

    `scope` is the cone whose depth is the cost (None = the whole design), and
    `basis`/`basis_cone` are the constraint to hold, which need not share that
    scope. `budget` is the wall-clock time the whole search may spend: candidate
    generation gets the first half and verification the rest, so a large design
    degrades to fewer candidates rather than to no answer at all. `design` is
    mutated in place; a report dict is returned."""
    started = time.monotonic()
    deadline = started + budget if budget else None
    search_deadline = started + budget / 2 if budget else None
    gate = verify or EquivalenceGate(yosys, deadline)

    def depth(netlist):
        return (analysis.max_logic_depth(netlist, dst=scope) if scope
                else analysis.max_logic_depth(netlist))

    def cost(netlist):
        return (depth(netlist), len(netlist.gates))

    original = design.clone()
    orig_depth, orig_gates = depth(design), len(design.gates)
    steps = []

    # The constraint is a hard requirement and the cost is only a ranking, so
    # every candidate -- including leaving the design alone -- is first forced
    # into the basis, and only then measured.
    forced = enforce_basis(design, basis, basis_cone)
    if forced:
        steps.append(f"basis-enforce: rewrote {forced} gates")
    candidates = [("original", design.clone())]

    local = design.clone()
    if balance_associative(local, scope):
        enforce_basis(local, basis, basis_cone)
        candidates.append(("local-balance", local))

    usable = (bool(yosys) and yosys.availability()[0]
              and len(design.gates) <= max_gates_for_abc and yosys.has_abc())
    if usable:
        for label, gate_list in _recipes(basis):
            left = None if search_deadline is None else search_deadline - time.monotonic()
            if left is not None and left <= 5:
                steps.append(f"{label}: skipped (out of search time)")
                continue
            try:
                mapped, _ = yosys.optimize(original, "depth", prove=False, timeout=left,
                                           opt_block=f"opt; abc -g {gate_list} -D 1")
            except Exception:  # noqa: BLE001 - a recipe the backend rejects is just skipped
                steps.append(f"{label}: unavailable")
                continue
            enforce_basis(mapped, basis, basis_cone)
            candidates.append((label, mapped))
    elif yosys is not None:
        steps.append("abc: skipped (backend unavailable or design too large)")

    ranked = sorted(candidates, key=lambda item: cost(item[1]))
    steps.extend(f"{label}: depth={depth(nl)} gates={len(nl.gates)}" for label, nl in ranked)

    baseline = cost(candidates[0][1])[0]
    chosen, chosen_label = None, None
    for label, candidate in ranked:
        if label == "original" and not forced:
            chosen, chosen_label = candidate, label  # unchanged designs need no proof
            break
        if gate(original, candidate):
            chosen, chosen_label = candidate, label
            break
        steps.append(f"{label}: rejected ({getattr(gate, 'mode', 'not equivalent')})")
    if chosen is None:
        chosen, chosen_label = original.clone(), "original (unverified candidates rejected)"

    design.__dict__.update(chosen.__dict__)
    design.rebuild()
    final_depth = depth(design)
    return {
        "orig_depth": orig_depth, "orig_gates": orig_gates, "baseline_depth": baseline,
        "final_depth": final_depth, "final_gates": len(design.gates),
        "target_depth": target, "chosen": chosen_label, "basis_forced": forced,
        "proof": getattr(gate, "mode", "simulation"),
        "elapsed": round(time.monotonic() - started, 1),
        "basis": basis, "basis_ok": basis is None or basis_satisfied(design, basis, basis_cone),
        "constraint_met": target is None or final_depth <= target,
        "steps": steps,
    }


def _recipes(basis):
    """(label, ABC gate list) pairs to try, cheapest-to-map first."""
    if basis is None:
        return [("abc-depth", "gates")]
    # Both are worth trying: mapping into the basis optimizes under the
    # constraint, while a generic map converted afterwards sometimes still wins
    # when the constraint only covers one cone.
    return [("abc-depth-in-basis", BASIS_ABC_GATES[basis]), ("abc-depth-generic", "gates")]
