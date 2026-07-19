from __future__ import annotations

import re
from pathlib import Path
from typing import List, Tuple

from .netlist_model import Gate, Netlist, PRIMITIVES, norm_const


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//.*", "", text)


def split_top(s: str, sep: str = ",") -> List[str]:
    out, cur, depth = [], [], 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == sep and depth == 0:
            item = "".join(cur).strip()
            if item:
                out.append(item)
            cur = []
        else:
            cur.append(ch)
    item = "".join(cur).strip()
    if item:
        out.append(item)
    return out


def expand_names(names: List[str], rng: Tuple[int, int] | None) -> List[str]:
    if rng is None:
        return names
    a, b = rng
    step = 1 if b >= a else -1
    bits = range(a, b + step, step)
    return [f"{n}[{i}]" for n in names for i in bits]


def parse_decl(stmt: str):
    m = re.match(r"\s*(input|output|wire)\s*(?:\[(\d+)\s*:\s*(\d+)\])?\s*(.*?)\s*$", stmt, re.S)
    if not m:
        return None
    kind, hi, lo, rest = m.groups()
    rng = (int(hi), int(lo)) if hi is not None else None
    names = [x.strip() for x in rest.replace("\n", " ").split(",") if x.strip()]
    return kind, rng, names


def parse_verilog(text: str) -> Netlist:
    text = strip_comments(text)
    mm = re.search(r"\bmodule\s+(\w+)\s*\((.*?)\)\s*;(.*)\bendmodule\b", text, re.S)
    if not mm:
        raise ValueError("No complete module found")
    module, ports_s, body = mm.groups()
    nl = Netlist(module=module, ports=[p.strip() for p in split_top(ports_s) if p.strip()])
    stmts = [s.strip() for s in body.split(";") if s.strip()]
    seen = {"input": set(), "output": set(), "wire": set()}
    for stmt in stmts:
        decl = parse_decl(stmt)
        if not decl:
            continue
        kind, rng, names = decl
        for base in names:
            previous = nl.declarations.get(base)
            # Public benchmarks sometimes redeclare ports as wires. Preserve the
            # stronger port direction so normalized output remains valid Verilog.
            if previous is None or previous[0] == "wire" or kind in {"input", "output"}:
                if not (kind == "wire" and previous and previous[0] in {"input", "output"}):
                    nl.declarations[base] = (kind, rng)
        expanded = expand_names(names, rng)
        unique = [name for name in expanded if name not in seen[kind]]
        seen[kind].update(unique)
        if kind == "input": nl.inputs.extend(unique)
        elif kind == "output": nl.outputs.extend(unique)
        else: nl.wires.extend(unique)

    for stmt in stmts:
        if re.match(r"\s*(input|output|wire)\b", stmt):
            continue
        gm = re.match(r"\s*(\w+)\s+(\w+)\s*\((.*)\)\s*$", stmt, re.S)
        if not gm:
            continue
        typ, name, args = gm.groups()
        typ = typ.lower()
        if typ not in PRIMITIVES:
            continue
        args = args.strip()
        if args.startswith("."):
            pm = {}
            for item in split_top(args):
                m = re.match(r"\.(\w+)\s*\(\s*(.*?)\s*\)$", item, re.S)
                if m:
                    pm[m.group(1)] = norm_const(m.group(2).strip())
            out_ports = ["Q"] if typ == "dff" else ["Y", "Z", "O", "out", "OUT", "Q"]
            out = next((pm[p] for p in out_ports if p in pm), None)
            if typ == "dff":
                in_order = [p for p in ["D", "CK", "RN", "SN"] if p in pm]
            else:
                in_order = [p for p in ["A", "B", "I", "D", "CK", "RN", "SN"] if p in pm and pm[p] != out]
                in_order.extend(p for p in pm if p not in out_ports and p not in in_order)
            ins = [pm[p] for p in in_order if pm[p] != out]
            nl.gates[name] = Gate(typ, name, out, ins, pm, True)
        else:
            pins = [norm_const(x.strip()) for x in split_top(args)]
            out = pins[0] if pins else None
            ins = pins[1:]
            nl.gates[name] = Gate(typ, name, out, ins, {}, False)
    nl.rebuild()
    return nl


def parse_file(path: str | Path) -> Netlist:
    return parse_verilog(Path(path).read_text())
