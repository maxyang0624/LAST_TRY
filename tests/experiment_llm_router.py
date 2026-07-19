#!/usr/bin/env python3
"""Experiment: pure-LLM tool routing vs. the deterministic regex router.

For each natural-language prompt line, ask the configured LLM to choose exactly
ONE typed EDA tool call, and compare it against the regex router (the validated
reference on the public testcases). Reports intent agreement and argument
agreement, and lists every disagreement for inspection.

This isolates *routing quality* (one LLM call per line, no design execution), so
it is cheap and fast. Use it to decide between rules-first and LLM-first planning.

Usage:
  python3 tests/experiment_llm_router.py -config config.yaml test01 test08 test16
  python3 tests/experiment_llm_router.py -config config.yaml --no-llm test01   # regex only
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from config import load_config
from agent.router import route
from agent.llm_client import route_with_llm


def normalize(intent):
    """Drop empty/None args so regex and LLM calls compare on real content."""
    if not intent:
        return None, {}
    name = intent.get("intent")
    args = {k: v for k, v in (intent.get("args") or {}).items() if v not in (None, "")}
    return name, args


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-config", required=True)
    ap.add_argument("cases", nargs="+", help="Explicit case names, e.g. test01 test08")
    ap.add_argument("--no-llm", action="store_true", help="Only show the regex routing (no API calls)")
    args = ap.parse_args()
    cfg = load_config(args.config)

    total = intent_agree = args_agree = llm_valid = 0
    mismatches = []
    for case in args.cases:
        prompt = ROOT / "testcase" / case / "prompt.txt"
        if not prompt.exists():
            print(f"!! missing {prompt}")
            continue
        for line in prompt.read_text().splitlines():
            if not line.strip():
                continue
            r_name, r_args = normalize(route(line, cfg))
            if args.no_llm:
                print(f"regex={r_name}/{r_args}  :: {line[:80]}")
                continue
            t0 = time.monotonic()
            l_name, l_args = normalize(route_with_llm(cfg, line))
            dt = time.monotonic() - t0
            total += 1
            llm_valid += l_name is not None
            i_ok = l_name == r_name
            a_ok = i_ok and l_args == r_args
            intent_agree += i_ok
            args_agree += a_ok
            flag = "OK  " if a_ok else (" ~ARGS" if i_ok else "XX INT")
            print(f"[{flag}] {dt:4.1f}s  regex={r_name}/{r_args}  llm={l_name}/{l_args}  :: {line[:60]}")
            if not a_ok:
                mismatches.append((case, line, r_name, r_args, l_name, l_args))

    if args.no_llm or total == 0:
        return 0
    print("\n=== SUMMARY ===")
    print(f"lines={total}  llm_valid={llm_valid} ({100*llm_valid/total:.0f}%)  "
          f"intent_agree={intent_agree} ({100*intent_agree/total:.0f}%)  "
          f"args_agree={args_agree} ({100*args_agree/total:.0f}%)")
    if mismatches:
        print("\n--- disagreements (regex is the reference) ---")
        for case, line, ri, ra, li, la in mismatches:
            print(f"  {case}: regex={ri}/{ra}")
            print(f"         llm  ={li}/{la}")
            print(f"         line :: {line[:90]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
