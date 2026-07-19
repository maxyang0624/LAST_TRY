#!/usr/bin/env python3
"""Automated answer validation across testcases.

Runs each case end-to-end and checks the system's *answers* (not just framing)
against independent oracles that do NOT reuse the engine's analysis code:
  - gate counts        -> independent count of the live netlist
  - PI/PO counts       -> independent declaration scan
  - path exists/avoid  -> fresh combinational BFS (DFF = boundary)
  - path enumeration   -> fresh simple-path (DAG) count
  - max logic depth    -> fresh longest-path
  - fan-in cone size   -> fresh reverse traversal
  - fanout / reachable -> fresh traversal
  - highest-fanout PI  -> fresh scan

Each answer is VERIFIED / MISMATCH / unchecked. A mismatch is either a real bug
or a semantic gap to investigate (this is how the test30 transform bug surfaced).

Usage:  python3 tests/validate_answers.py test08 test16 ...
        python3 tests/validate_answers.py --all
"""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.setrecursionlimit(1_000_000)

from config import Config
from session import SessionState
from agent.router import route


# ---------- independent oracles (fresh code, DFF = combinational boundary) ----------

def resolve(d, name):
    nets = set(d.inputs) | set(d.outputs) | set(d.wires)
    if name in nets or (name and name.strip() in {"1'b0", "1'b1"}):
        return name
    gate = d.gates.get(name)
    return gate.output if gate else name


def comb_succ(d):
    succ = {}
    for g in d.gates.values():
        if g.type == "dff" or not g.output:
            continue
        for pin in g.inputs:
            succ.setdefault(pin, []).append(g.output)
    return succ


def comb_pred(d):
    pred = {}
    for g in d.gates.values():
        if g.type == "dff" or not g.output:
            continue
        pred.setdefault(g.output, []).extend(g.inputs)
    return pred


def reach(graph, src, avoid=None):
    seen = {src}
    stack = [src]
    while stack:
        node = stack.pop()
        for nxt in graph.get(node, []):
            if nxt == avoid or nxt in seen:
                continue
            seen.add(nxt)
            stack.append(nxt)
    return seen


def path_exists(d, src, dst, avoid=None):
    if src == avoid:
        return False
    return dst in reach(comb_succ(d), src, avoid)


def count_paths(d, src, dst):
    succ = comb_succ(d)
    can = reach(comb_pred(d), dst)  # nodes that can reach dst (reverse)
    if src not in can:
        return 0
    memo = {}

    def dfs(node):  # combinational netlist is a DAG -> plain memoization is exact
        if node == dst:
            return 1
        if node in memo:
            return memo[node]
        memo[node] = 0
        total = sum(dfs(m) for m in succ.get(node, []) if m in can)
        memo[node] = total
        return total

    return dfs(src)


def max_depth(d, src, dst):
    pred = comb_pred(d)
    NEG = -10 ** 9
    memo = {}

    def longest(node):  # longest gate-count path from src to node
        if node == src:
            return 0
        if node in memo:
            return memo[node]
        memo[node] = NEG
        best = NEG
        for parent in pred.get(node, []):
            value = longest(parent)
            if value > NEG // 2:
                best = max(best, value + 1)
        memo[node] = best
        return best

    value = longest(dst)
    return value if value > NEG // 2 else 0


def fanin_gate_count(d, net):
    seen = reach(comb_pred(d), net)
    return sum(1 for g in d.gates.values() if g.output in seen)


def fanout_gate_count(d, net):
    seen = reach(comb_succ(d), net)
    return sum(1 for g in d.gates.values() if g.output in seen and g.output != net)


def signal_fanout(d, net):
    return sum(g.inputs.count(net) for g in d.gates.values())


def highest_fanout_input(d):
    best = None
    for net in d.inputs:
        count = signal_fanout(d, net)
        if best is None or (count, net) > best[1:]:
            best = (net, count, net)
    return (best[0], best[1]) if best else (None, 0)


# ---------- response parsers (extract the value the grader would read) ----------

def num(pattern, text):
    m = re.search(pattern, text)
    return int(m.group(1)) if m else None


# ---------- per-intent checks: (oracle_value, system_value) ----------

def check(intent, args, design, body):
    """Return (label, oracle, system) for a checkable answer, else None."""
    if intent == "gate_counts":
        oracle = dict(Counter(g.type for g in design.gates.values()))
        sys_total = num(r"Total gates: (\d+)", body)
        order = {}
        for typ, val in re.findall(r"([A-Z]+)=(\d+)", body):
            order[typ.lower()] = int(val)
        sys_val = (sys_total, {k: v for k, v in order.items() if v})
        ora_val = (len(design.gates), {k: v for k, v in oracle.items() if v})
        return ("gate_counts", ora_val, sys_val)
    if intent == "type_count":
        typ = args.get("type")
        oracle = sum(1 for g in design.gates.values() if g.type == typ)
        return (f"type_count[{typ}]", oracle, num(r"gates: (\d+)", body))
    if intent == "pio_count":
        return ("pio_count", (len(design.inputs), len(design.outputs)),
                (num(r"input bits: (\d+)", body), num(r"output bits: (\d+)", body)))
    if intent in ("path_exists",) and "src" in args and "dst" in args:
        oracle = path_exists(design, resolve(design, args["src"]), resolve(design, args["dst"]))
        return ("path_exists", oracle, "does not exist" not in body and "exist" in body)
    if intent == "path_avoid":
        oracle = path_exists(design, resolve(design, args["src"]), resolve(design, args["dst"]),
                             resolve(design, args["avoid"]))
        return ("path_avoid", oracle, "does not exist" not in body)
    if intent == "enumerate_paths":
        oracle = count_paths(design, resolve(design, args["src"]), resolve(design, args["dst"]))
        return ("enumerate_paths", oracle, num(r"Found (\d+) paths", body))
    if intent == "max_depth" and args.get("src") and args.get("dst"):
        oracle = max_depth(design, resolve(design, args["src"]), resolve(design, args["dst"]))
        return ("max_depth", oracle, num(r"depth is (\d+)", body))
    if intent == "fanin_count":
        oracle = fanin_gate_count(design, resolve(design, args["net"]))
        return ("fanin_count", oracle, num(r"contains (\d+) gates", body))
    if intent == "signal_fanout":
        oracle = signal_fanout(design, resolve(design, args["net"]))
        return ("signal_fanout", oracle, num(r"is (\d+)\.", body))
    if intent == "reachable_gates":
        oracle = fanout_gate_count(design, resolve(design, args["net"]))
        return ("reachable_gates", oracle, num(r": (\d+)\.", body))
    if intent == "highest_fanout_input":
        net, count = highest_fanout_input(design)
        return ("highest_fanout_input", count, num(r"fanout=(\d+)", body))
    return None


CHECKABLE = {"gate_counts", "type_count", "pio_count", "path_exists", "path_avoid",
             "enumerate_paths", "max_depth", "fanin_count", "signal_fanout",
             "reachable_gates", "highest_fanout_input"}


def run_case(case):
    cfg = Config({"yosys": {"binary": str(ROOT / "tools/yosys/bin/yosys"), "timeout": "120"}}, ROOT)
    session = SessionState(cfg)
    verified = mismatches = checked = unchecked = 0
    details = []
    for line in (ROOT / "testcase" / case / "prompt.txt").read_text().splitlines():
        if not line.strip():
            continue
        intent = (route(line, cfg) or {}).get("intent")
        args = (route(line, cfg) or {}).get("args", {})
        body = session.handle(line).split("\n", 1)[1].rsplit("\n#END", 1)[0]
        if intent not in CHECKABLE:
            continue
        try:
            result = check(intent, args, session.design, body)
        except Exception as exc:  # noqa: BLE001
            result = (intent, f"ORACLE-ERROR:{exc}", None)
        if result is None:
            unchecked += 1
            continue
        label, oracle, system = result
        checked += 1
        if system is None:
            unchecked += 1
            continue
        if oracle == system:
            verified += 1
        else:
            mismatches += 1
            details.append(f"    MISMATCH {label}: oracle={oracle} system={system} :: {line[:60]}")
    return verified, mismatches, unchecked, details


def main():
    args = sys.argv[1:]
    if args == ["--all"] or not args:
        cases = sorted(p.parent.name for p in (ROOT / "testcase").glob("test*/prompt.txt"))
    else:
        cases = args
    total_v = total_m = total_u = 0
    for case in cases:
        v, m, u, details = run_case(case)
        flag = "OK " if m == 0 else "XX "
        print(f"{flag}{case}: verified={v} mismatch={m} unchecked={u}", flush=True)
        for line in details:
            print(line, flush=True)
        total_v += v
        total_m += m
        total_u += u
    print(f"\nTOTAL: verified={total_v} mismatch={total_m} unchecked={total_u}")
    return 1 if total_m else 0


if __name__ == "__main__":
    raise SystemExit(main())
