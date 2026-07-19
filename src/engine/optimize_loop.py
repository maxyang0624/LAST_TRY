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

from engine import analysis
from engine.boolean import equivalent_outputs
from engine.transform import balance_associative, optimize_gate_count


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
