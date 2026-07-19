#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from config import Config
from parser.verilog_parser import parse_file
from session import SessionState


def run_case(case_dir: Path):
    session = SessionState(Config({"yosys": {
        "binary": str(ROOT / "tools/yosys/bin/yosys"),
        "timeout": "240",
    }}, ROOT))
    failures = []
    started = time.monotonic()
    for line_number, line in enumerate((case_dir / "prompt.txt").read_text().splitlines(), 1):
        if not line.strip():
            continue
        response = session.handle(line)
        expected_id = session.response_id
        if not response.startswith(f"#RESPONSE {expected_id}\n") or not response.endswith(f"#END {expected_id}\n"):
            failures.append(f"line {line_number}: malformed response framing")
        if "Request failed:" in response or "Unsupported request" in response:
            failures.append(f"line {line_number}: {response.splitlines()[1]}")
    output = case_dir / f"{case_dir.name}_out.v"
    if output.exists():
        try:
            parse_file(output)
        except Exception as exc:
            failures.append(f"output parse failed: {exc}")
    else:
        failures.append("expected output netlist was not written")
    return time.monotonic() - started, failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", nargs="+", help="Explicit case names, e.g. test01 test23")
    args = parser.parse_args()
    selected = args.cases
    total_failures = 0
    for name in selected:
        elapsed, failures = run_case(ROOT / "testcase" / name)
        status = "PASS" if not failures else "FAIL"
        print(f"{name}: {status} ({elapsed:.2f}s)", flush=True)
        for failure in failures:
            print(f"  {failure}", flush=True)
        total_failures += len(failures)
    return 1 if total_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
