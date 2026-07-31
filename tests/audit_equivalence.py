#!/usr/bin/env python3
"""Cross-case equivalence audit (independent regression guard).

Runs each named testcase end-to-end and checks that the written output netlist is
functionally equivalent to the originally loaded input — the contest's hardest
requirement ("no unintended functional change" => zero credit if violated). Uses a
ABC CEC/formal proof when feasible, falling back to the bit-parallel simulator.

Usage:
  python3 tests/audit_equivalence.py test28 test40
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from config import Config
from session import SessionState
from parser.verilog_parser import parse_file
from engine.boolean import equivalent_outputs
from engine.yosys import YosysEngine, YosysError


def audit(case: str):
    cfg = Config({"yosys": {"binary": str(ROOT / "tools/yosys/bin/yosys"), "timeout": "120"}}, ROOT)
    session = SessionState(cfg)
    for line in (ROOT / "testcase" / case / "prompt.txt").read_text().splitlines():
        if line.strip():
            session.handle(line)
    output = ROOT / "testcase" / case / f"{case}_out.v"
    if not session.original_source or not output.exists():
        return "NO-OUTPUT", ""
    original = parse_file(session.original_source)
    final = parse_file(output)
    engine = YosysEngine(cfg, ROOT)
    available, _ = engine.availability()
    if available and len(final.gates) <= 30000:
        try:
            result = engine.equivalent(original, final)
            return ("EQUIV" if result.ok else "NOT-EQUIV"), "abc-cec/formal"
        except YosysError:
            pass
    ok, mode = equivalent_outputs(original, final)
    return ("EQUIV" if ok else "NOT-EQUIV"), f"sim-{mode}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", nargs="+", help="Explicit case names, e.g. test28 test40")
    args = parser.parse_args()
    failures = 0
    for case in args.cases:
        start = time.monotonic()
        try:
            verdict, mode = audit(case)
        except Exception as exc:  # noqa: BLE001 - report and keep going
            verdict, mode = "ERROR", str(exc)[:100]
        print(f"{case}: {verdict} ({mode}) {time.monotonic() - start:.1f}s", flush=True)
        if verdict not in ("EQUIV", "NO-OUTPUT"):
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
