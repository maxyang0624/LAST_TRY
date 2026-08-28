from __future__ import annotations

import os

from pathlib import Path
from typing import Iterable, List

from .netlist_model import Netlist, is_const


def base_name(bit: str) -> str:
    return bit.split("[", 1)[0]


def compact_decl(nl: Netlist, kind: str) -> List[str]:
    bases = [b for b, (k, _) in nl.declarations.items() if k == kind]
    lines = []
    for b in bases:
        k, rng = nl.declarations[b]
        if rng:
            lines.append(f"  {kind} [{rng[0]}:{rng[1]}] {b};")
        else:
            lines.append(f"  {kind} {b};")
    remaining = []
    src = nl.inputs if kind == "input" else nl.outputs if kind == "output" else nl.wires
    for n in src:
        b = base_name(n)
        if b not in nl.declarations and n not in remaining and not is_const(n):
            remaining.append(n)
    for chunk in chunks(remaining, 10):
        if chunk:
            lines.append(f"  {kind} {', '.join(chunk)};")
    return lines


def chunks(xs: Iterable[str], n: int):
    xs = list(xs)
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def write_verilog(nl: Netlist) -> str:
    nl.rebuild()
    lines = [f"module {nl.module}({', '.join(nl.ports)});"]
    lines.extend(compact_decl(nl, "input"))
    lines.extend(compact_decl(nl, "output"))
    used_internal = sorted({g.output for g in nl.gates.values() if g.output and g.output not in nl.inputs and g.output not in nl.outputs and not is_const(g.output)} |
                           {i for g in nl.gates.values() for i in g.inputs if i not in nl.inputs and i not in nl.outputs and not is_const(i)})
    for w in used_internal:
        if w not in nl.wires:
            nl.wires.append(w)
    lines.extend(compact_decl(nl, "wire"))
    for g in nl.gates.values():
        if g.type == "dff" and (g.named or g.port_map):
            pm = dict(g.port_map)
            if g.output:
                pm["Q"] = g.output
            if g.inputs:
                for p, v in zip(["D", "CK", "RN", "SN"], g.inputs):
                    pm[p] = v
            order = [p for p in ["RN", "SN", "CK", "D", "Q"] if p in pm]
            order += [p for p in pm if p not in order]
            lines.append(f"  dff {g.name}({', '.join(f'.{p}({pm[p]})' for p in order)});")
        else:
            pins = [g.output] + list(g.inputs)
            lines.append(f"  {g.type} {g.name}({', '.join(p for p in pins if p is not None)});")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def write_file(nl: Netlist, path: str | Path) -> None:
    """Emit the netlist, replacing the target only once it is complete.

    The output netlist is what later questions in the testcase are graded
    against, so a run that is cut off part-way through must leave the previous
    file intact rather than a truncated one. os.replace is atomic within a
    filesystem, so the target is never observed half-written."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".partial")
    temp.write_text(write_verilog(nl))
    os.replace(temp, target)
