from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from parser.verilog_writer import write_verilog
from parser.netlist_model import Gate, Netlist, CONST0, CONST1


class YosysError(RuntimeError):
    pass


@dataclass(frozen=True)
class YosysResult:
    ok: bool
    output: str
    returncode: int
    script: str


DFF_MODEL = r"""
module dff(RN, SN, CK, D, Q);
  input RN, SN, CK, D;
  output reg Q;
  always @(posedge CK or negedge RN or negedge SN) begin
    if (!RN) Q <= 1'b0;
    else if (!SN) Q <= 1'b1;
    else Q <= D;
  end
endmodule
"""

DFF_BLACKBOX = r"""
(* blackbox *) module dff(RN, SN, CK, D, Q);
  input RN, SN, CK, D;
  output Q;
endmodule
"""


def _safe_script_path(path: Path):
    text = str(path.resolve())
    if any(ch in text for ch in "\"\\;\n\r\0"):
        raise YosysError(f"Unsafe Yosys path: {path}")
    return '"' + text + '"'


class YosysEngine:
    """Single-threaded Yosys/ABC/formal adapter with generated scripts only."""

    def __init__(self, config, workdir: Path):
        self.config = config
        self.workdir = Path(workdir).resolve()

    @property
    def binary(self):
        configured = os.path.expandvars(os.path.expanduser(str(self.config.yosys_binary)))
        path = Path(configured)
        candidates = []
        if path.is_absolute():
            candidates.append(path)
        elif path.parent != Path("."):
            candidates.extend([self.config.source_dir / path, Path(__file__).resolve().parents[2] / path])
        else:
            found = shutil.which(configured)
            if found:
                candidates.append(Path(found))
        # Source checkouts intentionally do not carry the large relocatable tool
        # bundle (it lives in the submission tarball).  A config written for that
        # bundle should still work in a development checkout with Yosys on PATH.
        if path.name == "yosys":
            found = shutil.which("yosys")
            if found:
                candidates.append(Path(found))
        return next((str(p.resolve()) for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)

    def availability(self):
        if not self.config.yosys_enabled:
            return False, "Yosys is disabled in config"
        if not self.binary:
            return False, f"Yosys executable not found: {self.config.yosys_binary}"
        return True, self.binary

    def run_script(self, script: str, cwd: Path | None = None, timeout: float | None = None):
        """`timeout` overrides the configured ceiling for one call, so a caller
        working against a request deadline can spend exactly what it has left."""
        available, reason = self.availability()
        if not available:
            raise YosysError(reason)
        limit = max(1.0, min(timeout, self.config.yosys_timeout)) if timeout else self.config.yosys_timeout
        directory = Path(cwd or self.workdir)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="cada_yosys_", dir=directory) as temp:
            script_path = Path(temp) / "run.ys"
            script_path.write_text(script)
            try:
                proc = subprocess.run(
                    [self.binary, "-Q", "-T", "-s", str(script_path)],
                    cwd=directory,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=limit,
                    check=False,
                    env={**os.environ, "OMP_NUM_THREADS": "1"},
                )
            except subprocess.TimeoutExpired as exc:
                raise YosysError(f"Yosys timed out after {limit:.0f}s") from exc
            return YosysResult(proc.returncode == 0, proc.stdout.strip(), proc.returncode, script)

    def _write_design(self, design, path: Path):
        text = write_verilog(design)
        if any(g.type == "dff" for g in design.gates.values()):
            text += "\n" + DFF_MODEL
        path.write_text(text)

    def _write_blackbox_design(self, design, path: Path):
        text = write_verilog(design)
        if any(g.type == "dff" for g in design.gates.values()):
            text += "\n" + DFF_BLACKBOX
        path.write_text(text)

    def techmap_path(self):
        candidates = [
            Path(__file__).resolve().parents[2] / "tools/yosys/share/techmap.v",
        ]
        return next((path.resolve() for path in candidates if path.is_file()), None)

    def check(self, design):
        with tempfile.TemporaryDirectory(prefix="cada_check_", dir=self.workdir) as temp:
            source = Path(temp) / "design.v"
            self._write_design(design, source)
            script = "\n".join([
                f"read_verilog {_safe_script_path(source)}",
                f"hierarchy -check -top {design.module}",
                "proc",
                "check -assert",
                "stat",
            ]) + "\n"
            return self.run_script(script, self.workdir)

    def equivalent(self, before, after, timeout: float | None = None):
        if before.module != after.module:
            return YosysResult(False, "Top module names differ", 1, "")
        # Purely combinational designs (no DFF) get a combinational SAT: the
        # sequential flow (clk2fflogic + bounded seq SAT) is needless and times out
        # on large netlists (e.g. a 16k-gate, 261-input design never finishes), so a
        # real equivalence-preserving optimization would be wrongly rejected. The
        # combinational miter check is both sound/complete here and fast.
        combinational = not self._has_dff(before) and not self._has_dff(after)
        if not combinational:
            transition = self._sequential_transition_cec(before, after)
            if transition is not None:
                return transition
        # Fast tier: ABC combinational equivalence checking. ABC's `cec` is sound,
        # complete, and orders of magnitude faster than Yosys `sat` on large miters
        # (a 16k-gate / 261-input check that times out under sat finishes in <1s),
        # returning a counterexample input pattern on mismatch. Fall through to the
        # SAT flow only if cec is unavailable or inconclusive.
        if combinational:
            cec = self._combinational_cec(before, after, timeout)
            if cec is not None:
                return cec
        prep = "proc; flatten; opt_clean" if combinational else "proc; flatten; async2sync; clk2fflogic; opt_clean"
        sat_cmd = ("sat -prove-asserts -verify -timeout 120" if combinational
                   else "sat -seq 2 -set-init-zero -prove-asserts -verify -timeout 120")
        with tempfile.TemporaryDirectory(prefix="cada_equiv_", dir=self.workdir) as temp:
            temp = Path(temp)
            gold = temp / "gold.v"
            gate = temp / "gate.v"
            self._write_design(before, gold)
            self._write_design(after, gate)
            top = before.module
            script = "\n".join([
                f"read_verilog {_safe_script_path(gold)}",
                f"hierarchy -check -top {top}",
                prep,
                f"rename {top} gold",
                "design -stash gold_design",
                "design -reset",
                f"read_verilog {_safe_script_path(gate)}",
                f"hierarchy -check -top {top}",
                prep,
                f"rename {top} gate",
                "design -stash gate_design",
                "design -reset",
                "design -copy-from gold_design -as gold gold",
                "design -copy-from gate_design -as gate gate",
                "miter -equiv -flatten -make_assert gold gate equiv",
                "hierarchy -top equiv",
                prep.replace("proc; flatten; ", ""),
                sat_cmd,
            ]) + "\n"
            return self.run_script(script, self.workdir, timeout)

    @staticmethod
    def _has_dff(design):
        return any(g.type == "dff" for g in design.gates.values())

    @property
    def abc_binary(self):
        if not self.binary:
            return None
        candidate = Path(self.binary).parent / "yosys-abc"
        return str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None

    def _write_aiger(self, design, aig_path, work, timeout=None):
        source = work / (aig_path.stem + ".v")
        self._write_design(design, source)
        script = "\n".join([
            f"read_verilog {_safe_script_path(source)}",
            f"hierarchy -check -top {design.module}",
            "proc; flatten; aigmap",
            f"write_aiger {_safe_script_path(aig_path)}",
        ]) + "\n"
        result = self.run_script(script, work, timeout)
        if not result.ok or not aig_path.exists():
            raise YosysError("AIG export for cec failed")

    @staticmethod
    def _write_bench(design, path):
        """Write ABC's compact BENCH format directly from primitive gates.

        This bypasses two full Yosys parses for property cones.  Net names are
        canonicalized, so packed-bit syntax and unusual Verilog identifiers cannot
        confuse the BENCH reader, and both compared designs get identical PI order.
        """
        gate_nets = {
            net for gate in design.gates.values()
            for net in ([gate.output] if gate.output else []) + list(gate.inputs)
        }
        nets = sorted(
            net for net in (design.all_nets() | gate_nets)
            if net not in {CONST0, CONST1, "0", "1"}
        )
        inputs = sorted(set(design.inputs))
        names = {net: f"pi{index}" for index, net in enumerate(inputs)}
        internal = [net for net in nets if net not in names]
        names.update({net: f"n{index}" for index, net in enumerate(internal)})
        lines = [f"INPUT({names[net]})" for net in inputs]
        # BENCH has no portable literal syntax.  Derive constants from a harmless
        # PI; if the cone has no inputs, add the same synthetic PI to both designs.
        seed = names[inputs[0]] if inputs else "__formal_seed"
        if not inputs:
            lines.append(f"INPUT({seed})")
        lines.extend([
            f"__formal_seed_n = NOT({seed})",
            f"__formal_zero = AND({seed}, __formal_seed_n)",
            "__formal_one = NOT(__formal_zero)",
        ])

        def mapped(net):
            if net in {CONST0, "0"}:
                return "__formal_zero"
            if net in {CONST1, "1"}:
                return "__formal_one"
            return names[net]

        supported = {"and", "or", "nand", "nor", "not", "buf", "xor", "xnor"}
        for gate in design.gates.values():
            if gate.type not in supported or not gate.output:
                raise YosysError(f"BENCH CEC does not support cell type {gate.type}")
            pins = ", ".join(mapped(pin) for pin in gate.inputs)
            lines.append(f"{mapped(gate.output)} = {gate.type.upper()}({pins})")
        for index, net in enumerate(design.outputs):
            output = f"po{index}"
            lines.append(f"{output} = BUF({mapped(net)})")
            lines.append(f"OUTPUT({output})")
        path.write_text("\n".join(lines) + "\n")

    def _combinational_cec(self, before, after, timeout=None):
        """Combinational equivalence via ABC `cec`. Returns a YosysResult, or None
        if ABC is unavailable / the result is inconclusive (caller falls back to SAT).
        Both designs share the same module interface, so the AIG port order matches."""
        abc = self.abc_binary
        if abc is None:
            return None
        try:
            with tempfile.TemporaryDirectory(prefix="cada_cec_", dir=self.workdir) as temp:
                temp = Path(temp)
                self._write_bench(before, temp / "gold.bench")
                self._write_bench(after, temp / "gate.bench")
                proc = subprocess.run(
                    [abc, "-c", "cec gold.bench gate.bench"],
                    cwd=temp, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    timeout=min(timeout, self.config.yosys_timeout) if timeout else self.config.yosys_timeout,
                    check=False,
                    env={**os.environ, "OMP_NUM_THREADS": "1"},
                )
        except (YosysError, subprocess.TimeoutExpired, OSError):
            return None
        out = proc.stdout or ""
        if "are equivalent" in out and "NOT equivalent" not in out:
            return YosysResult(True, out.strip(), 0, "abc cec")
        if "NOT equivalent" in out or "Input pattern" in out:
            return YosysResult(False, out.strip(), 1, "abc cec")
        return None

    @staticmethod
    def _fresh_name(design, prefix):
        used = design.all_nets() | set(design.gates) | set(design.ports)
        name = prefix
        serial = 0
        while name in used:
            serial += 1
            name = f"{prefix}_{serial}"
        return name

    def _combinational_view(self, design, initial_dff_zero=False):
        """Cut every DFF at Q and return a purely combinational transition view.

        DFF outputs become fresh scalar primary inputs, avoiding input/output and
        packed-bus declaration conflicts when Q is also a primary output.  With
        ``initial_dff_zero`` they are constants instead, matching contest queries
        that explicitly use the initial state.
        """
        view = design.clone()
        q_map = {}
        dffs = [gate.clone() for gate in view.gates.values() if gate.type == "dff"]
        used_names = view.all_nets() | set(view.gates) | set(view.ports)
        state_serial = 0
        for gate in dffs:
            if not gate.output:
                continue
            if initial_dff_zero:
                q_map[gate.output] = CONST0
            else:
                prefix = f"__formal_state_{gate.name}"
                state = prefix
                while state in used_names:
                    state_serial += 1
                    state = f"{prefix}_{state_serial}"
                used_names.add(state)
                q_map[gate.output] = state
                view.inputs.append(state)
                view.ports.append(state)
                view.declarations[state] = ("input", None)

        for gate in view.gates.values():
            if gate.type != "dff":
                gate.inputs = [q_map.get(pin, pin) for pin in gate.inputs]
                gate.port_map = {port: q_map.get(net, net) for port, net in gate.port_map.items()}
        for gate in dffs:
            view.gates.pop(gate.name, None)

        # Preserve a primary output driven directly by a DFF Q.
        for q, replacement in q_map.items():
            if q in view.outputs:
                name = self._fresh_name(view, "__formal_state_output")
                view.gates[name] = Gate("buf", name, q, [replacement])
        view.rebuild()
        return view, q_map, dffs

    def _add_query_output(self, design, source, name="__formal_query"):
        query = self._fresh_name(design, name)
        design.outputs.append(query)
        design.ports.append(query)
        design.declarations[query] = ("output", None)
        gate_name = self._fresh_name(design, "__formal_query_buf")
        design.gates[gate_name] = Gate("buf", gate_name, query, [source])
        design.rebuild()
        return query

    def _keep_only_output(self, design, keep):
        for base, (kind, bit_range) in list(design.declarations.items()):
            if kind == "output" and base != keep:
                design.declarations[base] = ("wire", bit_range)
                if base not in design.inputs:
                    design.ports = [port for port in design.ports if port != base]
        design.outputs = [keep]
        # Prune aggressively before invoking ABC.  Exact property checks then scale
        # with the queried cone rather than the entire 100k-gate netlist.
        needed = {keep}
        stack = [keep]
        while stack:
            net = stack.pop()
            driver = design.driver(net)
            if not driver:
                continue
            for pin in driver.inputs:
                if pin not in needed:
                    needed.add(pin)
                    stack.append(pin)
        design.gates = {
            name: gate for name, gate in design.gates.items()
            if gate.output in needed
        }
        design.rebuild()

    def _query_design(self, design, signal, initial_dff_zero=False, swap=None):
        view, q_map, _ = self._combinational_view(design, initial_dff_zero)
        source = q_map.get(signal, signal)
        if swap:
            a, b = swap
            a = q_map.get(a, a)
            b = q_map.get(b, b)
            for gate in view.gates.values():
                gate.inputs = [b if pin == a else a if pin == b else pin for pin in gate.inputs]
            source = b if source == a else a if source == b else source
            view.rebuild()
        query = self._add_query_output(view, source)
        self._keep_only_output(view, query)
        return view

    def prove_signals_equivalent(self, design, a, b):
        """Sound, complete combinational proof over PI and DFF.Q boundaries."""
        left = self._query_design(design, a)
        right = self._query_design(design, b)
        return self._combinational_cec(left, right)

    def prove_signal_constant(self, design, signal, value):
        """Exact initial-state constant proof (all DFF Q values are zero)."""
        left = self._query_design(design, signal, initial_dff_zero=True)
        right = self._query_design(
            design, CONST1 if value == CONST1 else CONST0,
            initial_dff_zero=True,
        )
        return self._combinational_cec(left, right)

    def prove_symmetry(self, design, output, a, b):
        """Prove f(...,a,...,b,...) == f(...,b,...,a,...) exactly."""
        normal = self._query_design(design, output)
        swapped = self._query_design(design, output, swap=(a, b))
        return self._combinational_cec(normal, swapped)

    def prove_nand_equivalent(self, design, a, b, target):
        """Prove NAND(a,b) == target for arbitrary signals already in a design."""
        left = self._query_design(design, target)
        right, q_map, _ = self._combinational_view(design)
        a, b = q_map.get(a, a), q_map.get(b, b)
        value = self._fresh_name(right, "__formal_nand_value")
        gate_name = self._fresh_name(right, "__formal_nand_gate")
        right.gates[gate_name] = Gate("nand", gate_name, value, [a, b])
        right.ensure_wire(value)
        query = self._add_query_output(right, value)
        self._keep_only_output(right, query)
        return self._combinational_cec(left, right)

    def _sequential_transition_cec(self, before, after):
        """Exact one-step transition-relation equivalence for named DFF state.

        The engine never performs retiming/state re-encoding.  Treating each DFF.Q
        as a primary input and comparing primary outputs plus every D/CK/RN/SN pin
        is therefore a complete sequential equivalence proof for all transforms it
        can generate, unlike the former two-cycle bounded SAT check.
        """
        before_names = sorted(g.name for g in before.gates.values() if g.type == "dff")
        after_names = sorted(g.name for g in after.gates.values() if g.type == "dff")
        if before_names != after_names:
            return None
        left, left_q, left_dffs = self._combinational_view(before)
        right, right_q, right_dffs = self._combinational_view(after)
        left_by_name = {g.name: g for g in left_dffs}
        right_by_name = {g.name: g for g in right_dffs}
        if sorted(left_q.values()) != sorted(right_q.values()):
            return None

        def expose(view, dff_map, q_map):
            used = view.all_nets() | set(view.gates) | set(view.ports)
            serial = 0
            for name in before_names:
                gate = dff_map[name]
                for index, pin in enumerate(gate.inputs):
                    mapped = q_map.get(pin, pin)
                    prefix = f"__formal_{name}_pin_{index}"
                    output = prefix
                    while output in used:
                        serial += 1
                        output = f"{prefix}_{serial}"
                    used.add(output)
                    gate_name = f"__formal_transition_buf_{serial}"
                    while gate_name in used:
                        serial += 1
                        gate_name = f"__formal_transition_buf_{serial}"
                    used.add(gate_name)
                    view.outputs.append(output)
                    view.ports.append(output)
                    view.declarations[output] = ("output", None)
                    view.gates[gate_name] = Gate("buf", gate_name, output, [mapped])
            view.rebuild()

        expose(left, left_by_name, left_q)
        expose(right, right_by_name, right_q)
        return self._combinational_cec(left, right)

    def has_abc(self):
        result = self.run_script("help abc\n")
        return result.ok and "No such command" not in result.output

    def optimize(self, design, objective="area", opt_block=None, prove=True, timeout=None):
        techmap = self.techmap_path()
        if techmap is None:
            raise YosysError("techmap.v not found for portable ABC mapping")
        if not self.has_abc():
            raise YosysError("Yosys was built without ABC support")
        with tempfile.TemporaryDirectory(prefix="cada_abc_", dir=self.workdir) as temp:
            temp = Path(temp)
            source, output = temp / "design.v", temp / "optimized.json"
            self._write_blackbox_design(design, source)
            block = opt_block or ("opt; abc -g gates -D 1" if objective == "depth" else "opt; abc -g gates")
            if block.startswith("abc_script:"):
                abc_script = temp / "portfolio.abc"
                abc_script.write_text(block.split(":", 1)[1] + "\n")
                delay = " -D 1" if objective == "depth" else ""
                block = f"opt; abc -g gates{delay} -script {_safe_script_path(abc_script)}"
            script = "\n".join([
                f"read_verilog {_safe_script_path(source)}",
                f"hierarchy -check -top {design.module}",
                "proc; flatten",
                f"techmap -map {_safe_script_path(techmap)}",
                block,
                "clean",
                f"write_json {_safe_script_path(output)}",
            ]) + "\n"
            result = self.run_script(script, self.workdir, timeout)
            if not result.ok or not output.exists():
                raise YosysError(result.output[-4000:] or "ABC optimization failed")
            optimized = netlist_from_yosys_json(json.loads(output.read_text()), design)
            if prove:
                proof = self.equivalent(design, optimized)
                if not proof.ok:
                    raise YosysError("ABC result failed formal equivalence")
            return optimized, result

    # Whole-Yosys optimization blocks tried by optimize_best(), light to aggressive.
    # freduce does SAT-based functional reduction (merges equivalent nodes); iterating
    # opt+abc drives toward a fixpoint. All map to generic gates. Robust (no fragile
    # ABC -script overrides); a block the backend rejects is skipped at runtime.
    _RESYN2 = (
        "balance; rewrite; refactor; balance; rewrite; rewrite -z; "
        "balance; refactor -z; rewrite -z; balance"
    )
    _COMPRESS2 = (
        "balance -l; rewrite -l; refactor -l; balance -l; rewrite -l; "
        "rewrite -z -l; balance -l; refactor -z -l; rewrite -z -l; balance -l"
    )
    AREA_RECIPES = [
        "opt; abc -g gates",
        "opt; abc -g gates; opt; abc -g gates",
        f"abc_script:{_RESYN2}; map",
        f"abc_script:{_COMPRESS2}; map",
        "opt; freduce; opt; abc -g gates",
        "opt -full; freduce; opt; abc -g gates; opt; abc -g gates",
    ]
    DEPTH_RECIPES = [
        "opt; abc -g gates -D 1",
        "opt; abc -g gates -D 1; opt; abc -g gates -D 1",
        f"abc_script:{_COMPRESS2}; map -D 1",
        f"abc_script:{_RESYN2}; map -D 1",
        "opt; freduce; abc -g gates -D 1",
    ]

    def optimize_best(self, design, objective="area", cost=None, recipes=None):
        """Try several recipes and return the lowest-cost result that is SAT-proven
        equivalent. Candidates are generated WITHOUT per-recipe proofs (fast), ranked
        by cost, then proven cheapest-first so only the winner pays for a SAT check.
        Default cost for area is gate count; callers pass a cost callable for depth or
        combined objectives. A recipe the backend rejects is skipped."""
        if cost is None:
            cost = lambda nl: len(nl.gates)
        if recipes is None:
            full = self.AREA_RECIPES if objective == "area" else self.DEPTH_RECIPES
            # A broad portfolio pays off on small cones.  Above 4k gates, keep one
            # stock ABC flow and one structurally different resyn/compress flow so
            # an interactive request cannot multiply into six large synthesis jobs.
            if len(design.gates) > 4000:
                recipes = [full[0], full[2]]
            else:
                recipes = full
        candidates = []
        for cmd in recipes:
            try:
                candidate, result = self.optimize(design, objective, opt_block=cmd, prove=False)
            except YosysError:
                continue
            candidates.append((cost(candidate), candidate, result))
        candidates.sort(key=lambda item: item[0])
        for _value, candidate, result in candidates:
            try:
                if self.equivalent(design, candidate).ok:
                    return candidate, result
            except YosysError:
                continue
        raise YosysError("no equivalent optimization recipe succeeded")


def netlist_from_yosys_json(data, original: Netlist):
    module = data["modules"].get(original.module)
    if module is None:
        raise YosysError(f"Optimized JSON lacks top module {original.module}")
    bit_names = {"0": CONST0, "1": CONST1, "x": "1'bx", "z": "1'bz"}

    def bind(bit, name, force=False):
        key = str(bit)
        if force or key not in bit_names:
            bit_names[key] = name

    for base, port in module.get("ports", {}).items():
        decl = original.declarations.get(base)
        bits = port.get("bits", [])
        if len(bits) == 1:
            bind(bits[0], base, True)
        else:
            low = min(decl[1]) if decl and decl[1] else 0
            for index, bit in enumerate(bits):
                bind(bit, f"{base}[{low + index}]", True)
    for name, info in module.get("netnames", {}).items():
        if info.get("hide_name"):
            continue
        bits = info.get("bits", [])
        if len(bits) == 1:
            bind(bits[0], name)
        else:
            decl = original.declarations.get(name)
            low = min(decl[1]) if decl and decl[1] else 0
            for index, bit in enumerate(bits):
                bind(bit, f"{name}[{low + index}]")

    def net(bit):
        key = str(bit)
        if key not in bit_names:
            bit_names[key] = f"_abc_n_{key}"
        return bit_names[key]

    result = Netlist(original.module)
    result.ports = list(original.ports)
    result.inputs = list(original.inputs)
    result.outputs = list(original.outputs)
    result.declarations = dict(original.declarations)
    result.wires = [name for name in bit_names.values() if name not in result.inputs and name not in result.outputs and not name.startswith("1'b")]
    simple = {
        "$_AND_": "and", "$_NAND_": "nand", "$_OR_": "or", "$_NOR_": "nor",
        "$_XOR_": "xor", "$_XNOR_": "xnor", "$_NOT_": "not", "$_BUF_": "buf",
    }
    serial = 0

    def fresh(prefix="_abc_g_"):
        nonlocal serial
        serial += 1
        return f"{prefix}{serial}"

    for json_name, cell in module.get("cells", {}).items():
        typ = cell["type"]
        conn = cell.get("connections", {})
        name = json_name if not cell.get("hide_name") and json_name.isidentifier() else fresh()
        if typ in simple:
            output = net(conn["Y"][0])
            inputs = [net(conn[p][0]) for p in ("A", "B") if p in conn]
            result.gates[name] = Gate(simple[typ], name, output, inputs)
        elif typ in {"$_ANDNOT_", "$_ORNOT_"}:
            inverted = net(conn["B"][0]); temp = f"_abc_n_inv_{serial + 1}"
            inv_name = fresh("_abc_not_")
            result.gates[inv_name] = Gate("not", inv_name, temp, [inverted])
            name = fresh()
            gate_type = "and" if typ == "$_ANDNOT_" else "or"
            result.gates[name] = Gate(gate_type, name, net(conn["Y"][0]), [net(conn["A"][0]), temp])
        elif typ == "dff":
            port_map = {port: net(bits[0]) for port, bits in conn.items() if bits}
            dff_name = json_name if json_name.isidentifier() else fresh("_abc_dff_")
            result.gates[dff_name] = Gate(
                "dff", dff_name, port_map.get("Q"),
                [port_map[p] for p in ("D", "CK", "RN", "SN") if p in port_map],
                port_map, True,
            )
        else:
            raise YosysError(f"Unsupported optimized cell type: {typ}")
    used = {g.output for g in result.gates.values() if g.output} | {pin for g in result.gates.values() for pin in g.inputs}
    result.wires = sorted((set(result.wires) | {name for name in used if name not in result.inputs and name not in result.outputs and not name.startswith("1'b")}))
    result.rebuild()
    return result
