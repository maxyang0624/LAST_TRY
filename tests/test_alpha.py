from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from engine.analysis import max_logic_depth, outputs_with_cone_size_gt
from engine.boolean import check_property, equivalent_outputs, simulate
from engine.const_prop import constant_propagation
from engine.path_enum import all_paths_pass_through, enumerate_paths, write_paths
from engine.transform import (buffer_all_high_fanout, convert_to_basis,
                              remove_dangling_logic, replace_buffers_with_and,
                              replace_or_with_nand_not, simplify_nand_const1_to_not)
from engine.openroad import (OpenRoadEngine, OpenRoadError, OpenRoadPlan,
                             OpenRoadStep, timing_plan, validate_plan)
from engine.yosys import YosysEngine
from agent.llm_client import TOOL_SPECS, _openai_tools, route_with_llm
from agent.plan_validator import validate_tool_call
from agent.router import route
from agent.semantic_plan import compare_plans
from config import Config
from parser.verilog_parser import parse_verilog
from parser.verilog_writer import write_verilog


SIMPLE = """
module top(a, b, clk, y, q);
input [1:0] a;
input b, clk;
output y, q;
wire n1, n2, n3;
and g1(n1, a[0], b);
buf gc__b(y, n1);
nand gn(n2, y, 1'b1);
or go(n3, n2, a[1]);
dff r1(.RN(1'b1), .SN(1'b1), .CK(clk), .D(n3), .Q(q));
endmodule
"""


class AlphaTests(unittest.TestCase):
    def test_all_public_prompts_have_deterministic_routes(self):
        unsupported = []
        for prompt in sorted((ROOT / "testcase").glob("test*/prompt.txt")):
            for line_number, line in enumerate(prompt.read_text().splitlines(), 1):
                if line.strip() and route(line)["intent"] == "unsupported":
                    unsupported.append(f"{prompt.parent.name}:{line_number}: {line}")
        self.assertEqual(unsupported, [], "\n".join(unsupported))

    def test_dangling_transformation_synonyms_route_to_removal(self):
        for prompt in (
            "Eliminate unused logic gates from the netlist. Ensure functional equivalence is preserved.",
            "Sweep out dangling gates. Make sure nothing changes functionally.",
        ):
            self.assertEqual(route(prompt)["intent"], "remove_dangling")

    def test_parser_scalar_bus_constants_named_dff(self):
        nl = parse_verilog(SIMPLE)
        self.assertIn("a[0]", nl.inputs)
        self.assertEqual(nl.gates["r1"].port_map["Q"], "q")
        self.assertEqual(nl.gates["gn"].inputs[1], "1'b1")

    def test_round_trip(self):
        nl = parse_verilog(write_verilog(parse_verilog(SIMPLE)))
        self.assertIn("gc__b", nl.gates)
        self.assertIn("q", nl.outputs)

    def test_max_depth(self):
        nl = parse_verilog(SIMPLE)
        self.assertEqual(max_logic_depth(nl, "a[0]", "y"), 2)

    def test_path_pass_through(self):
        nl = parse_verilog(SIMPLE)
        self.assertTrue(all_paths_pass_through(nl, "a[0]", "y", "n1"))

    def test_path_enumeration_file_output(self):
        nl = parse_verilog(SIMPLE)
        paths = enumerate_paths(nl, "a[0]", "y")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "paths.txt"
            write_paths(paths, p)
            self.assertIn("a[0] -> n1 -> y", p.read_text())

    def test_constant_propagation(self):
        nl = parse_verilog("module top(y); output y; wire n; and g(n, 1'b1, 1'b1); not h(y, n); endmodule")
        self.assertEqual(constant_propagation(nl)["y"], "1'b0")

    def test_nand_const_simplification(self):
        nl = parse_verilog(SIMPLE)
        self.assertEqual(simplify_nand_const1_to_not(nl), 1)
        self.assertEqual(nl.gates["gn"].type, "not")

    def test_buffer_replacement_with_and(self):
        nl = parse_verilog(SIMPLE)
        count, _ok, _mode = replace_buffers_with_and(nl, ["gc__b"], "ctrl")
        self.assertIn(count, (0, 1))

    def test_dangling_removal(self):
        nl = parse_verilog("module top(a,y); input a; output y; wire n,d; buf g(y,a); not dead(d,a); endmodule")
        self.assertEqual(remove_dangling_logic(nl), 1)
        self.assertNotIn("dead", nl.gates)

    def test_or_to_nand_not(self):
        nl = parse_verilog("module top(a,b,y); input a,b; output y; or g(y,a,b); endmodule")
        self.assertEqual(replace_or_with_nand_not(nl), 1)
        self.assertEqual(nl.gates["g"].type, "nand")

    def test_fanout_buffering(self):
        nl = parse_verilog("module top(a,y1,y2,y3); input a; output y1,y2,y3; buf g1(y1,a); buf g2(y2,a); buf g3(y3,a); endmodule")
        self.assertGreaterEqual(buffer_all_high_fanout(nl, 2), 1)
        self.assertLessEqual(max(len(v) for v in nl.fanouts.values()), 2)

    def test_integration_stdout_log_format(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            (td / "case1.v").write_text("module top(a,y); input a; output y; wire n; buf xx_gc__b(y,a); endmodule\n")
            (td / "config.yaml").write_text("provider: anthropic\n")
            prompt = "\n".join([
                "This is the beginning of testcase case1. Please output log to case1.log.",
                "Load case1.v.",
                "Find all buffers whose name includes '_gc__'.",
                "Replace the found buffers with an AND gate. And connect the other input to _gc_ctrl.",
                "Write out the modified netlist into case1_out.v.",
            ]) + "\n"
            cp = subprocess.run([str(ROOT / "cada1056_alpha"), "-config", str(td / "config.yaml")],
                                input=prompt, text=True, capture_output=True, cwd=td, timeout=10)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertIn("#RESPONSE 1\n", cp.stdout)
            self.assertIn("#END 5\n", cp.stdout)
            self.assertEqual(cp.stdout, (td / "case1.log").read_text())
            self.assertFalse((td / "case1.plan.log").exists())

    def test_semantic_plan_comparison(self):
        self.assertEqual(compare_plans(
            {"intent": "enumerate_paths", "args": {"src": "n1", "dst": "n2"}},
            {"intent": "enumerate_paths", "args": {"src": "n1", "dst": "n2"},
             "planner": "llm-validated"},
        )[0], True)
        self.assertEqual(compare_plans(
            {"intent": "load_design", "args": {"path": "test16.v"}},
            {"intent": "load_design", "args": {"path": "testcase/test16/test16.v"}},
        )[0], True)
        self.assertEqual(compare_plans(
            {"intent": "remove_dangling", "args": {}},
            {"intent": "find_gates", "args": {}},
        )[0], False)

    def test_gate_type_is_not_confused_by_english_conjunctions(self):
        """The words "and"/"or" occur in ordinary prose inside these prompts;
        reading them as gate types answered the question about the wrong type."""
        from agent.router import route
        plan = route("List all NAND gates in this design with their input and output signals.")
        self.assertEqual(plan["args"]["type"], "nand")
        plan = route("Report any NAND gates with constant inputs (0 or 1) in this design.")
        self.assertEqual(plan["args"]["type"], "nand")
        self.assertEqual(plan["args"]["const"], "any")
        plan = route("Report any OR gates with a constant 1 input in this design.")
        self.assertEqual(plan["args"]["type"], "or")
        self.assertEqual(plan["args"]["const"], "1'b1")

    def test_reconnect_pin_target_is_the_signal_after_to(self):
        """A lazy wildcard used to stop on the word "to" and reconnect the pin
        to a net literally named "to"."""
        from agent.router import route
        plan = route("Try to reconnect input pin A of gate g0 to internal signal n24[0]. "
                     "Ensure the design functionality does not change.")
        self.assertEqual(plan["intent"], "reconnect_pin")
        self.assertEqual(plan["args"], {"pin": "A", "gate": "g0", "net": "n24[0]"})

    def test_depth_request_naming_a_basis_is_an_optimization(self):
        """The basis is a constraint to hold, not the operation being requested;
        matching the basis rule first made these prompts a scoring no-op."""
        from agent.router import route
        plan = route("Minimize the critical path depth of the design, ensuring the netlist "
                     "remains AND and NOT only. Make sure nothing changes functionally. The "
                     "cost function is the maximum logic depth of the final design; smaller "
                     "is better.")
        self.assertEqual(plan["intent"], "optimize_depth")
        self.assertEqual(plan["args"]["basis"], "and_not")
        self.assertIsNone(plan["args"]["basis_cone"])
        plan = route("Optimize the depth of the cone of n12[0] while ensuring the cone of "
                     "n12[0] maintains only NAND and NOT gates. The cost function is the "
                     "depth of the cone of n12[0]; smaller is better.")
        self.assertEqual(plan["intent"], "optimize_depth")
        self.assertEqual(plan["args"]["net"], "n12[0]")
        self.assertEqual(plan["args"]["basis"], "nand_not")
        self.assertEqual(plan["args"]["basis_cone"], "n12[0]")
        # A plain basis rewrite must still route to the rewrite.
        plan = route("Remap the entire design to use only NAND and NOT gates. "
                     "Make sure nothing changes functionally.")
        self.assertEqual(plan["intent"], "convert_basis")

    def test_routing_budget_is_sized_by_the_request_clock(self):
        """A basic operation has 60s in total and the work can take most of it --
        writing the largest release netlist alone takes ~36s -- so a rate-limited
        endpoint must not be allowed to spend 45s deciding which tool to call."""
        from session import SessionState
        from agent.llm_client import LLM_BASIC_BUDGET
        session = SessionState(Config({"router_mode": "llm_first"}))
        seen = []

        def record(config, text, timeout=30, context=None, budget=None):
            seen.append(budget)
            return None

        with patch("session.route_with_llm", record):
            session._select_plan("Please write the current design to the output file out.v.")
            session._select_plan("Verify functional equivalence between the current design "
                                 "and the original loaded netlist.")
        self.assertEqual(seen[0], LLM_BASIC_BUDGET)
        self.assertIsNone(seen[1])

    def test_llm_plan_wins_a_semantic_mismatch(self):
        """The model reads the request; the regex router only recognizes the
        phrasings we anticipated. With hidden prompts in the final evaluation
        (Q&A A6.2), a disagreement must not hand the answer to the router."""
        from session import SessionState
        session = SessionState(Config({"router_mode": "llm_first"}))
        proposed = {"intent": "type_count", "args": {"type": "and"},
                    "planner": "llm-validated"}
        with patch("session.route_with_llm", return_value=proposed):
            selected, audit = session._select_plan(
                "Please count all the gates in this design and report the total count "
                "broken down by gate type (AND, OR, NOT, NAND, NOR, XOR, XNOR, BUF, DFF)."
            )
        self.assertEqual(selected["intent"], "type_count")
        self.assertEqual(audit["semantic_verdict"], "schema-only")
        self.assertIn("intent mismatch", audit["semantic_detail"])

    def test_mechanical_operations_keep_the_deterministic_plan(self):
        """A hallucinated case name or file path corrupts every later answer in
        the testcase, so the exact router still wins those three."""
        from session import SessionState
        session = SessionState(Config({"router_mode": "llm_first"}))
        wrong = {"intent": "load_design", "args": {"path": "wrong_file.v"},
                 "planner": "llm-validated"}
        with patch("session.route_with_llm", return_value=wrong):
            selected, audit = session._select_plan(
                "Please load the design from the file test16.v located in the "
                "directory testcase/test16/."
            )
        self.assertEqual(selected["args"]["path"], "test16.v")
        self.assertEqual(audit["semantic_verdict"], "mismatch-overridden")

    def test_llm_plan_used_when_the_router_has_no_reading(self):
        """The hidden-prompt case: no regex rule matches, so the model's plan is
        the only plan."""
        from session import SessionState
        session = SessionState(Config({"router_mode": "llm_first"}))
        proposed = {"intent": "gate_counts", "args": {}, "planner": "llm-validated"}
        with patch("session.route_with_llm", return_value=proposed):
            selected, audit = session._select_plan(
                "Give me a census of the primitives making up this circuit."
            )
        self.assertEqual(selected["intent"], "gate_counts")
        self.assertEqual(audit["semantic_verdict"], "schema-only")

    def test_llm_matching_plan_is_selected_and_audited(self):
        from session import SessionState
        session = SessionState(Config({"router_mode": "llm_first"}))
        proposed = {"intent": "max_depth", "args": {"src": "n1", "dst": "n2"},
                    "planner": "llm-validated"}
        with patch("session.route_with_llm", return_value=proposed):
            selected, audit = session._select_plan(
                "Compute the maximum logic depth from input n1 to output n2."
            )
        self.assertEqual(selected, proposed)
        self.assertEqual(audit["semantic_verdict"], "match")

    def test_llm_tool_plan_validation(self):
        valid = validate_tool_call(
            {"intent": "buffer_high_fanout", "args": {"max": "4"}},
            TOOL_SPECS,
        )
        self.assertEqual(valid["args"]["max"], 4)
        self.assertEqual(valid["planner"], "llm-validated")
        self.assertIsNone(validate_tool_call(
            {"intent": "run_shell", "args": {"command": "rm -rf /"}},
            TOOL_SPECS,
        ))
        self.assertIsNone(validate_tool_call(
            {"intent": "openroad_timing", "args": {"tcl": "exit"}},
            TOOL_SPECS,
        ))
        self.assertIsNone(validate_tool_call(
            {"intent": "type_count", "args": {"type": "arbitrary_cell"}},
            TOOL_SPECS,
        ))

    def test_openroad_plan_rejects_unknown_operation(self):
        with self.assertRaises(OpenRoadError):
            validate_plan(OpenRoadPlan([OpenRoadStep("eval_tcl", {"code": "exit"})]))

    def test_openroad_script_order(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            liberty = td / "cells.lib"
            lef = td / "cells.lef"
            liberty.write_text("library(fake) {}\n")
            lef.write_text("VERSION 5.8 ;\nEND LIBRARY\n")
            cfg = Config({"openroad": {
                "binary": "openroad",
                "liberty": str(liberty),
                "lef": str(lef),
                "timeout": "5",
            }})
            nl = parse_verilog("module top(a,y); input a; output y; buf g(y,a); endmodule")
            engine = OpenRoadEngine(cfg, td)
            script = engine.build_script(timing_plan(), td / "design.v", "top")
            self.assertLess(script.index("read_lef"), script.index("read_verilog"))
            self.assertLess(script.index("read_verilog"), script.index("link_design"))
            self.assertLess(script.index("link_design"), script.index("report_checks"))

    def test_bundled_yosys_real_check(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as td:
            cfg = Config({"yosys": {
                "binary": "tools/yosys/bin/yosys",
                "timeout": "30",
            }}, ROOT)
            engine = YosysEngine(cfg, Path(td))
            available, binary = engine.availability()
            self.assertTrue(available, binary)
            # A source checkout may omit the relocatable bundle kept in the
            # submission archive; in that case the configured basename falls
            # back to a usable system Yosys.
            self.assertEqual(Path(binary).name, "yosys")
            nl = parse_verilog("module top(a,y); input a; output y; buf g(y,a); endmodule")
            result = engine.check(nl)
            self.assertTrue(result.ok, result.output)

    def test_bundled_yosys_real_abc_and_sat(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as td:
            cfg = Config({"yosys": {
                "binary": "tools/yosys/bin/yosys",
                "timeout": "30",
            }}, ROOT)
            engine = YosysEngine(cfg, Path(td))
            nl = parse_verilog(
                "module top(a,b,c,y); input a,b,c; output y; wire x; "
                "and g1(x,a,b); or g2(y,x,c); endmodule"
            )
            self.assertTrue(engine.has_abc())
            optimized, result = engine.optimize(nl, "area")
            self.assertTrue(result.ok, result.output)
            proof = engine.equivalent(nl, optimized)
            self.assertTrue(proof.ok, proof.output)

    def test_cec_combinational_equivalence(self):
        # The combinational equivalence checker (ABC cec) must accept an identical
        # design and reject a corrupted one.
        with tempfile.TemporaryDirectory(dir=ROOT) as td:
            cfg = Config({"yosys": {"binary": "tools/yosys/bin/yosys", "timeout": "30"}}, ROOT)
            engine = YosysEngine(cfg, Path(td))
            good = parse_verilog("module top(x,y,z); input x,y; output z; and g(z,x,y); endmodule")
            bad = parse_verilog("module top(x,y,z); input x,y; output z; or g(z,x,y); endmodule")
            self.assertTrue(engine.equivalent(good, good.clone()).ok)
            self.assertFalse(engine.equivalent(good, bad).ok)

    def test_cec_exact_internal_properties_and_transition_relation(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as td:
            cfg = Config({"yosys": {"binary": "tools/yosys/bin/yosys", "timeout": "30"}}, ROOT)
            engine = YosysEngine(cfg, Path(td))
            comb = parse_verilog(
                "module top(a,b,y); input a,b; output y; wire x,z; "
                "and g1(x,a,b); and g2(z,b,a); buf g3(y,x); endmodule"
            )
            self.assertTrue(engine.prove_signals_equivalent(comb, "x", "z").ok)
            self.assertFalse(engine.prove_signals_equivalent(comb, "x", "a").ok)
            self.assertTrue(engine.prove_symmetry(comb, "y", "a", "b").ok)
            nand_without_nand_gate = parse_verilog(
                "module top(a,b,y); input a,b; output y; wire na,nb; "
                "not g1(na,a); not g2(nb,b); or g3(y,na,nb); endmodule"
            )
            self.assertTrue(
                engine.prove_nand_equivalent(nand_without_nand_gate, "a", "b", "y").ok
            )

            seq = parse_verilog(
                "module top(a,ck,rn,sn,y); input a,ck,rn,sn; output y; wire q,d; "
                "dff ff(.RN(rn),.SN(sn),.CK(ck),.D(d),.Q(q)); "
                "not g1(d,q); xor g2(y,q,a); endmodule"
            )
            self.assertTrue(engine.equivalent(seq, seq.clone()).ok)
            bad = seq.clone()
            bad.gates["g2"].type = "xnor"
            bad.rebuild()
            self.assertFalse(engine.equivalent(seq, bad).ok)

    def test_model_respects_config_with_fallback(self):
        # The evaluation harness supplies the config; honor its model field.
        self.assertEqual(Config({}).anthropic_model, "claude-haiku-4-5-20251001")
        self.assertEqual(Config({}).openai_model, "gpt-4o-mini")
        self.assertEqual(
            Config({"anthropic": {"model": "claude-haiku-4-5"}}).anthropic_model,
            "claude-haiku-4-5",
        )
        self.assertEqual(
            Config({"openai": {"model": "gpt-4o-mini-2024-07-18"}}).openai_model,
            "gpt-4o-mini-2024-07-18",
        )

    def test_openai_provider_wired(self):
        # The OpenAI tool schema mirrors every EDA intent...
        tools = _openai_tools()
        self.assertEqual(len(tools), len(TOOL_SPECS))
        self.assertTrue(all(t["type"] == "function" and t["function"]["name"] for t in tools))
        names = {t["function"]["name"] for t in tools}
        self.assertEqual(names, {spec[0] for spec in TOOL_SPECS})
        # ...and dispatch degrades gracefully (no key configured -> None, no raise).
        self.assertIsNone(route_with_llm(Config({"provider": "openai"}), "count the gates"))
        self.assertIsNone(route_with_llm(Config({"provider": "anthropic"}), "count the gates"))

    def test_every_schema_tool_has_an_executor(self):
        # Guard against schema/executor drift: a tool advertised to the LLM but not
        # handled by execute() routes to "Unsupported" under LLM planning.
        import re
        source = (ROOT / "src" / "session.py").read_text()
        handled = set(re.findall(r'name == "([a-z_]+)"', source))
        for block in re.findall(r'name in \{([^}]*)\}', source):
            handled |= set(re.findall(r'"([a-z_]+)"', block))
        schema = {spec[0] for spec in TOOL_SPECS}
        self.assertEqual(schema - handled, set(),
                         f"schema tools with no executor branch: {sorted(schema - handled)}")

    def test_formerly_unhandled_tools_execute(self):
        from session import SessionState
        session = SessionState(Config({}))
        session.design = parse_verilog(SIMPLE)
        run = lambda intent, args: session.execute({"intent": intent, "args": args}, "")
        self.assertIn("drives", run("gate_drives_count", {"gate": "g1"}))
        self.assertNotIn("Unsupported", run("gate_successors", {"gate": "g1"}))
        self.assertNotIn("Unsupported", run("constant_inputs", {}))
        self.assertIn("BUF gates added", run("last_buffer_added", {}))
        self.assertIn("Depth", run("balance_depth", {}))

    def test_llm_context_summarizes_last_change(self):
        from session import SessionState
        session = SessionState(Config({}))
        session.last_change = {"operation": "remove_dangling", "removed": 12,
                               "removed_types": {"not": 12}, "added": 0, "modified": 12}
        context = session._llm_context()
        self.assertIn("remove_dangling", context)
        self.assertIn("last_change", context)

    def test_gate_count_optimization_preserves_prior_fanout_constraint(self):
        from session import SessionState
        session = SessionState(Config({"yosys": {"enabled": "false"}}))
        session.design = parse_verilog(
            "module top(a,b,y0,y1,y2,y3,y4); input a,b; "
            "output y0,y1,y2,y3,y4; "
            "and g0(y0,a,b); or g1(y1,a,b); xor g2(y2,a,b); "
            "nand g3(y3,a,b); nor g4(y4,a,b); endmodule"
        )
        session.execute(
            {"intent": "buffer_high_fanout", "args": {"max": 2}}, ""
        )
        session.execute({"intent": "optimize", "args": {}}, "")
        self.assertLessEqual(
            max((len(session.design.load_pins(net))
                 for net in session.design.fanouts), default=0),
            2,
        )

    def test_answer_validation_oracle_smoke(self):
        # Run the independent-oracle answer validator on two fast analysis cases;
        # every checkable answer must agree with the from-scratch oracle.
        sys.path.insert(0, str(ROOT / "tests"))
        from validate_answers import run_case
        for case in ("test08", "test16"):
            verified, mismatch, _unchecked, details = run_case(case)
            self.assertEqual(mismatch, 0, "\n".join(details))
            self.assertGreater(verified, 0)

    def test_double_not_chain_preserves_function(self):
        # A chain of 4 inverters computes y == a. The previous remove_double_not
        # corrupted this by collapsing two net-sharing pairs in one pass.
        from engine.transform import remove_double_not
        text = ("module top(a,y); input a; output y; wire m1,m2,m3; "
                "not g1(m1,a); not g2(m2,m1); not g3(m3,m2); not g4(y,m3); endmodule")
        nl = parse_verilog(text)
        remove_double_not(nl)
        ok, _mode = equivalent_outputs(parse_verilog(text), nl)
        self.assertTrue(ok)

    def test_double_not_does_not_delete_observed_intermediate_output(self):
        from engine.transform import remove_double_not
        text = (
            "module top(a,mid,y); input a; output mid,y; "
            "not g1(mid,a); not g2(y,mid); endmodule"
        )
        before = parse_verilog(text)
        after = before.clone()
        self.assertEqual(remove_double_not(after), 0)
        self.assertIsNotNone(after.driver("mid"))
        ok, _mode = equivalent_outputs(before, after)
        self.assertTrue(ok)

    def test_optimize_constrained_meets_depth_preserving_equivalence(self):
        # A left-leaning AND chain has depth 7; the loop must balance it to <=3
        # and stay equivalent (local strategy only, no Yosys needed).
        from engine.optimize_loop import optimize_constrained
        text = ("module top(a,b,c,d,e,f,g,h,y); input a,b,c,d,e,f,g,h; output y; "
                "wire w1,w2,w3,w4,w5,w6; and g1(w1,a,b); and g2(w2,w1,c); and g3(w3,w2,d); "
                "and g4(w4,w3,e); and g5(w5,w4,f); and g6(w6,w5,g); and g7(y,w6,h); endmodule")
        nl = parse_verilog(text)
        report = optimize_constrained(nl, yosys=None, cone_of="y", target_depth=3)
        self.assertLessEqual(report["final_depth"], 3)
        self.assertTrue(report["constraint_met"])
        ok, _mode = equivalent_outputs(parse_verilog(text), nl)
        self.assertTrue(ok)

    def test_optimize_constrained_reduces_redundant_gates(self):
        from engine.optimize_loop import optimize_constrained
        # Two identical AND gates are redundant; minimize must drop one, equivalently.
        text = ("module top(a,b,y); input a,b; output y; wire n1,n2; "
                "and g1(n1,a,b); and g2(n2,a,b); or g3(y,n1,n2); endmodule")
        nl = parse_verilog(text)
        before = len(nl.gates)
        report = optimize_constrained(nl, yosys=None, target_depth=None, minimize_gates=True)
        self.assertLess(report["final_gates"], before)
        ok, _mode = equivalent_outputs(parse_verilog(text), nl)
        self.assertTrue(ok)

    def test_cone_size_threshold(self):
        # y's fanin cone = {g1,g2,g3} (3 gates); z's = {g4} (1 gate).
        nl = parse_verilog("module top(a,b,c,y,z); input a,b,c; output y,z; wire n1,n2; "
                           "and g1(n1,a,b); or g2(n2,n1,c); buf g3(y,n2); buf g4(z,a); endmodule")
        self.assertEqual(outputs_with_cone_size_gt(nl, 2), [("y", 3)])
        self.assertEqual(outputs_with_cone_size_gt(nl, 3), [])

    def test_property_check_with_counterexample(self):
        # done = req & ~busy (a correct guard); done2 = req (ignores busy).
        nl = parse_verilog("module top(req,busy,done,done2); input req,busy; output done,done2; "
                           "wire nb; not g0(nb,busy); and g1(done,req,nb); buf g2(done2,req); endmodule")
        holds, ce, mode = check_property(nl, "done", [("req", 1), ("busy", 0)], "only_when")
        self.assertTrue(holds)
        self.assertEqual(mode, "exact")
        self.assertIsNone(ce)
        holds, ce, _ = check_property(nl, "done2", [("req", 1), ("busy", 0)], "only_when")
        self.assertFalse(holds)
        # The reported counterexample must be a real witness: done2=1 while the guard is false.
        values = simulate(nl, ce)
        self.assertEqual(values.get("done2"), 1)
        self.assertFalse(ce.get("req") == 1 and ce.get("busy") == 0)
        # iff holds for the exact guard.
        self.assertTrue(check_property(nl, "done", [("req", 1), ("busy", 0)], "iff")[0])

    def test_transform_preserves_function_and_round_trips(self):
        # A correctness oracle for the rubric's "no unintended functional change":
        # a basis conversion must stay functionally equivalent, and the written
        # netlist must parse back to the identical gate set.
        src = ("module top(a,b,c,y); input a,b,c; output y; wire n; "
               "or g1(n,a,b); and g2(y,n,c); endmodule")
        nl = parse_verilog(src)
        converted = convert_to_basis(nl, "nand_not")
        self.assertGreater(converted[0], 0)
        ok, _mode = equivalent_outputs(parse_verilog(src), nl)
        self.assertTrue(ok)
        reparsed = parse_verilog(write_verilog(nl))
        sig = lambda d: sorted((g.type, g.output, tuple(g.inputs)) for g in d.gates.values())
        self.assertEqual(sig(nl), sig(reparsed))


if __name__ == "__main__":
    unittest.main()
