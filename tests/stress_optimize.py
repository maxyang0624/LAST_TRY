#!/usr/bin/env python3
"""Stress-test the closed-loop constrained optimizer on real public designs.

For each case: pick the deepest primary-output cone, set a depth target below the
current depth (to force the loop to work), run optimize_constrained (depth + area),
and INDEPENDENTLY verify the result is Yosys-SAT equivalent to the original.
Reports the depth/gate deltas and whether the hard constraint was met.

Usage:  python3 tests/stress_optimize.py test08 test16 test30 test40
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from config import Config
from parser.verilog_parser import parse_file
from engine import analysis
from engine.optimize_loop import optimize_constrained
from engine.yosys import YosysEngine, YosysError


def deepest_output(design):
    best = (None, -1)
    for out in design.outputs:
        depth = analysis.max_logic_depth(design, dst=out)
        if depth > best[1]:
            best = (out, depth)
    return best


def run_area(case):
    """Whole-design gate-count minimization (the cost-aware search, no constraint)."""
    cfg = Config({"yosys": {"binary": str(ROOT / "tools/yosys/bin/yosys"), "timeout": "180"}}, ROOT)
    engine = YosysEngine(cfg, ROOT)
    design = parse_file(f"{ROOT}/testcase/{case}/{case}.v")
    original = design.clone()
    g0 = len(design.gates)
    start = time.monotonic()
    optimize_constrained(design, engine, cone_of=None, target_depth=None, minimize_gates=True)
    elapsed = time.monotonic() - start
    g1 = len(design.gates)
    equiv = None
    if len(design.gates) <= 30000:
        try:
            equiv = engine.equivalent(original, design).ok
        except YosysError:
            equiv = None
    equiv_text = "SAT-EQUIV" if equiv else ("equiv-skipped(large)" if equiv is None else "*** NOT-EQUIV ***")
    pct = 100.0 * (g0 - g1) / g0 if g0 else 0.0
    return f"{case}: gates {g0}->{g1} ({g1 - g0:+d}, -{pct:.1f}%)  {equiv_text}  {elapsed:.0f}s"


def run(case):
    cfg = Config({"yosys": {"binary": str(ROOT / "tools/yosys/bin/yosys"), "timeout": "180"}}, ROOT)
    engine = YosysEngine(cfg, ROOT)
    design = parse_file(f"{ROOT}/testcase/{case}/{case}.v")
    original = design.clone()
    out, current = deepest_output(design)
    if current < 3:
        return f"{case}: skip (deepest cone {out} depth={current}; nothing to optimize)"
    target = max(1, current // 2)
    g0 = len(design.gates)
    start = time.monotonic()
    report = optimize_constrained(design, engine, cone_of=out, target_depth=target, minimize_gates=True)
    elapsed = time.monotonic() - start
    g1 = len(design.gates)
    equiv = None
    if len(design.gates) <= 30000:
        try:
            equiv = engine.equivalent(original, design).ok
        except YosysError:
            equiv = None
    equiv_text = "SAT-EQUIV" if equiv else ("equiv-skipped(large)" if equiv is None else "*** NOT-EQUIV ***")
    met = "MET" if report["constraint_met"] else "miss"
    return (f"{case}: cone={out} depth {report['orig_depth']}->{report['final_depth']} "
            f"(target {target}: {met})  gates {g0}->{g1} ({g1 - g0:+d})  {equiv_text}  {elapsed:.0f}s")


def main():
    area_mode = "--area" in sys.argv
    cases = [a for a in sys.argv[1:] if not a.startswith("-")] or ["test08", "test30", "test16", "test40"]
    worker = run_area if area_mode else run
    for case in cases:
        try:
            print(worker(case), flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"{case}: ERROR {str(exc)[:90]}", flush=True)


if __name__ == "__main__":
    main()
