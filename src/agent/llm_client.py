from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.request

from .prompt_templates import LLM_ROUTER_PROMPT
from .plan_validator import validate_tool_call

# Default per-request network timeout (seconds). Comfortably inside the contest's
# 60s basic-op / 300s analysis budgets while leaving room for engine work.
DEFAULT_TIMEOUT = 30

# Hard ceiling on the total wall-clock time spent in the LLM path for one request
# (network + retries + backoff). Even if a basic operation is misphrased and slips
# through to the LLM, this keeps the whole request under the 60s basic-op budget.
LLM_TOTAL_BUDGET = 45.0

# The ceiling for requests on the 60s basic-operation clock. Routing is worth far
# less than the answer: under a rate-limited endpoint the full budget above leaves
# only ~15s to do the work, and writing the largest release netlist alone takes
# ~36s. Callers that can tell the two classes apart pass this instead.
LLM_BASIC_BUDGET = 20.0

# Transient failures (rate limits / gateway errors) are retried with exponential
# backoff so a single 429 does not silently drop the request onto the brittle
# regex fallback. Backoff is capped so total added delay stays well within budget.
MAX_RETRIES = 4
RETRY_STATUS = {429, 500, 502, 503, 504}
BACKOFF_CAP = 8.0

# Routing-level retries: how many times to re-ask the LLM when it returns no valid
# tool call (separate from _post's network-level retries for 429/5xx).
ROUTE_ATTEMPTS = 3

GATE_TYPES = ["and", "or", "not", "nand", "nor", "xor", "xnor", "buf", "dff"]
CONST_VALS = ["1'b0", "1'b1"]
# "any" is for requests that accept either value ("with constant inputs (0 or 1)").
CONST_FILTERS = ["1'b0", "1'b1", "any"]


def _net(desc):
    return {"type": "string", "description": desc}


# The system's internal EDA interface, described to the LLM as a tool schema.
# Each tool name matches an intent handled by SessionState.execute(). The LLM
# does not know these in advance; this is how we teach it (per the problem spec).
# (name, description, properties, required)
TOOL_SPECS = [
    ("begin", "Start a new testcase: reset all design state and set the case name. Use when the request announces the beginning of a testcase.",
     {"case": _net("The testcase name, e.g. 'test05'.")}, []),
    ("load_design", "Load/read a gate-level Verilog design from a .v file into the current design state.",
     {"path": _net("Path to the .v file, including any directory mentioned in the request.")}, ["path"]),
    ("write_design", "Write/output the current design to a gate-level Verilog .v file.",
     {"path": _net("Output .v file path.")}, ["path"]),
    ("gate_counts", "Report the total gate count broken down by gate type (AND, OR, NOT, NAND, NOR, XOR, XNOR, BUF, DFF).",
     {}, []),
    ("pio_count", "Report the number of primary inputs and primary outputs.", {}, []),
    ("port_widths", "Report the bit widths of the primary inputs or the primary outputs.",
     {"kind": {"type": "string", "enum": ["input", "output"]}}, ["kind"]),
    ("type_count", "Count how many gates of one specific primitive type exist.",
     {"type": {"type": "string", "enum": GATE_TYPES, "description": "Use 'buf' for buffer."}}, ["type"]),
    ("fanin_count", "Report the NUMBER OF GATES contained in a net's fan-in logic cone (the cone's size as an integer count). Do NOT use this for any question about depth, levels, or how deep something is -- those always use max_depth, even when the word 'cone' appears (e.g. 'depth of the cone of X' is max_depth, not this).",
     {"net": _net("The output/net whose fan-in cone size is measured.")}, ["net"]),
    ("find_gates", "Find/list gate instances, optionally filtered by primitive type and/or by a substring contained in the instance name.",
     {"type": {"type": "string", "enum": GATE_TYPES, "description": "Optional type filter; 'buf' for buffer."},
      "name_contains": _net("Optional substring that the instance name must contain."),
      "cone_of": _net("Optional output/net limiting the search to its fanin cone."),
      "const": {"type": "string", "enum": CONST_FILTERS,
                "description": "Keep only gates with this constant input; 'any' for either 0 or 1."}}, []),
    ("replace_found_buffers_with_and", "Replace the buffers found by the most recent find_gates call with 2-input AND gates, connecting the extra input to a control signal.",
     {"ctrl": _net("Control signal name wired to the extra AND input.")}, []),
    ("insert_and_before_buffers", "Insert an AND gate before buffers (optionally only those whose name contains a substring), connecting the extra input to a control signal.",
     {"name_contains": _net("Optional substring the buffer name must contain."),
      "ctrl": _net("Control signal name wired to the extra AND input.")}, []),
    ("max_depth", "Compute the maximum combinational logic DEPTH (number of logic levels / how many gates deep), optionally from a source net to a destination net. Use this for 'depth of the cone of X', 'logic depth', 'critical path depth', or 'levels deep'. This measures depth, NOT a count of gates.",
     {"src": _net("Optional source input/net."), "dst": _net("Optional destination output/net whose cone depth is measured.")}, []),
    ("deepest_output", "Find the output bit with the deepest (most logic levels) or largest (most gates) fan-in logic cone.",
     {"by": {"type": "string", "enum": ["depth", "cone"], "description": "'depth' for the deepest cone, 'cone' for the largest cone by gate count."},
      "among": _net("Optional comma-separated shortlist of outputs to compare, when the request names them.")}, []),
    ("path_avoid", "Determine whether a combinational path from src to dst exists that AVOIDS a given node.",
     {"src": _net("Source net."), "dst": _net("Destination net."), "avoid": _net("Node that must not be traversed.")},
     ["src", "dst", "avoid"]),
    ("path_exists", "Determine whether a combinational path from src to dst exists.",
     {"src": _net("Source net."), "dst": _net("Destination net.")}, ["src", "dst"]),
    ("all_paths_pass", "Determine whether EVERY path from src to dst passes through a given node.",
     {"src": _net("Source net."), "dst": _net("Destination net."), "must": _net("Node every path must pass through.")},
     ["src", "dst", "must"]),
    ("enumerate_paths", "Enumerate/list all combinational paths from src to dst.",
     {"src": _net("Source net."), "dst": _net("Destination net.")}, ["src", "dst"]),
    ("gate_drives_count", "Report how many gates are driven by a given gate's output.",
     {"gate": _net("Gate instance name.")}, ["gate"]),
    ("gate_successors", "List the immediate successor gates of a given gate.",
     {"gate": _net("Gate instance name.")}, ["gate"]),
    ("fanin_list", "List the transitive fan-in cone (set of nets) of a given net.",
     {"net": _net("The net whose transitive fan-in cone is listed.")}, ["net"]),
    ("reachable_gates", "List the gates reachable in the fan-out (transitive fan-out cone) of a given net or input.",
     {"net": _net("The net/input whose fan-out reachability is listed.")}, ["net"]),
    ("constant_inputs", "List gates that have a constant input, optionally restricted to one primitive type and/or one constant value.",
     {"const": {"type": "string", "enum": CONST_FILTERS, "description": "Optional specific constant value; 'any' for either."},
      "type": {"type": "string", "enum": GATE_TYPES, "description": "Optional primitive type filter."}}, []),
    ("signal_const", "Determine whether a signal is ALWAYS a constant value (0 or 1) regardless of all inputs.",
     {"net": _net("The signal/output to test."), "val": {"type": "string", "enum": CONST_VALS}}, ["net", "val"]),
    ("same_clock", "Determine whether two flip-flops are in the same clock domain.",
     {"dff1": _net("First flip-flop instance."), "dff2": _net("Second flip-flop instance.")}, ["dff1", "dff2"]),
    ("simplify_nand", "Simplify 2-input NAND gates with one input tied to constant 1 into inverters.", {}, []),
    ("simplify_constants", "Simplify gates by propagating their constant inputs.",
     {"type": {"type": "string", "enum": GATE_TYPES}}, []),
    ("remove_dangling", "Remove dangling gates and unused wires that do not affect any primary output.", {}, []),
    ("replace_not_buf", "Replace each inverter-followed-by-buffer pair with a single inverter.", {}, []),
    ("remove_double_not", "Collapse back-to-back inverter (double NOT) pairs.", {}, []),
    ("rename_gate", "Rename a gate instance, preserving functionality.",
     {"old": _net("Current gate name."), "new": _net("New gate name.")}, ["old", "new"]),
    ("rename_net", "Rename an internal signal/wire, preserving functionality.",
     {"old": _net("Current net name."), "new": _net("New net name.")}, ["old", "new"]),
    ("replace_or", "Replace 2-input OR gates with equivalent NAND/NOT logic, optionally only within the cone of a given output.",
     {"cone_of": _net("Optional output whose cone limits the rewrite.")}, []),
    ("signal_equiv", "Determine whether two internal signals are functionally equivalent.",
     {"a": _net("First signal."), "b": _net("Second signal.")}, ["a", "b"]),
    ("equiv_original", "Verify whether the current (possibly transformed) design is functionally equivalent to the originally loaded netlist.",
     {}, []),
    ("ffs_by_clock", "List the flip-flops driven by a given clock signal.",
     {"clock": _net("Clock net name.")}, ["clock"]),
    ("floating_check", "Report floating gate inputs and unconnected output ports.", {}, []),
    ("last_buffer_added", "Report how many BUF gates were added by the last buffer insertion.", {}, []),
    ("optimize", "Reduce/optimize gate count via safe local rewrites, verifying equivalence afterwards.",
     {"cone_of": _net("Optional output/net limiting optimization to its fanin cone.")}, []),
    ("balance_depth", "Restructure logic to reduce/balance critical-path depth.", {}, []),
    ("buffer_high_fanout", "Insert buffers so that no gate/net drives more than a given maximum fanout.",
     {"max": {"type": "integer", "description": "Maximum allowed fanout."},
      "net": _net("Optional specific signal; omit for the whole design.")}, []),
    ("yosys_status", "Report availability of the real Yosys and ABC executables.", {}, []),
    ("cone_counts", "Count each primitive gate type in a net's fan-in cone (per-type gate counts, not depth).", {"net": _net("Cone root.")}, ["net"]),
    ("shared_fanin", "List gates shared by two fanin cones.", {"a": _net("First cone root."), "b": _net("Second cone root.")}, ["a", "b"]),
    ("direct_fanout", "List direct load gates of a net or gate output.", {"point": _net("Net or gate name.")}, ["point"]),
    ("signal_fanout", "Report direct pin-load fanout of a signal.", {"net": _net("Signal name.")}, ["net"]),
    ("highest_fanout_input", "Find the primary input with greatest direct fanout.", {}, []),
    ("gate_info", "Report a gate's type, output and input pins.", {"gate": _net("Gate instance.")}, ["gate"]),
    ("max_depth_dff", "Report maximum combinational depth ending at any DFF D pin.", {}, []),
    ("max_reg_depth", "Report maximum combinational register-to-register depth.", {}, []),
    ("outputs_depth_gt", "List outputs with depth greater than a threshold.", {"threshold": {"type": "integer"}}, ["threshold"]),
    ("outputs_cone_size_gt", "List primary outputs whose fan-in logic cone contains more than a given number of gates.",
     {"threshold": {"type": "integer", "description": "Gate-count threshold."}}, ["threshold"]),
    ("gate_on_max_path", "Check whether a gate lies on a maximum-depth path.", {"gate": _net("Gate instance.")}, ["gate"]),
    ("register_paths", "Enumerate all register-to-register combinational paths.", {}, []),
    ("direct_paths", "List zero-gate direct PI-to-PO paths.", {}, []),
    ("articulation", "List articulation/cut nets between source and destination.", {"src": _net("Source."), "dst": _net("Destination.")}, ["src", "dst"]),
    ("cut_check", "Check whether a net is a cut on any PI-to-PO connection.", {"net": _net("Candidate net.")}, ["net"]),
    ("boolean_expression", "Derive a Boolean expression for a signal in primary inputs and DFF-Q boundaries.", {"net": _net("Signal.")}, ["net"]),
    ("symmetry", "Check whether an output function is symmetric in two inputs.", {"output": _net("Function output."), "a": _net("First input."), "b": _net("Second input.")}, ["output", "a", "b"]),
    ("property_check", "Verify a conditional property on an output and give a counterexample if it fails: whether an output is asserted (=1) only when given signal conditions hold (e.g. 'done is asserted only when req=1 and busy=0').",
     {"output": _net("The output/signal asserted."),
      "condition": _net("Comma-separated signal=value guard conditions, e.g. \"req=1,busy=0\"."),
      "relation": {"type": "string", "enum": ["only_when", "iff"], "description": "only_when: output=1 implies the conditions; iff: output=1 exactly when the conditions hold."}},
     ["output", "condition"]),
    ("find_nand_pair", "Find existing signal pairs whose NAND is equivalent to a target.", {"target": _net("Target signal.")}, ["target"]),
    ("dff_enable", "Report DFF D-input enable/hold structures.", {"count_only": {"type": "boolean"}}, []),
    ("dangling_check", "Count dangling gates without modifying the design.", {}, []),
    ("buffer_each_load", "Insert one dedicated buffer for every load pin of a signal.", {"net": _net("Signal to buffer.")}, ["net"]),
    ("convert_basis", "Convert all or selected gates to an equivalent allowed gate basis.",
     {"basis": {"type": "string", "enum": ["nand_not", "nor_not", "and_not"]},
      "cone_of": _net("Optional cone root."),
      "only_type": {"type": "string", "enum": GATE_TYPES}}, ["basis"]),
    ("optimize_depth", "Minimize logic depth (critical path / number of logic levels), optionally for one cone, to an optional target, and optionally while keeping the netlist inside a required gate basis. Use this -- not convert_basis -- whenever the request asks to reduce/minimize/optimize depth, even if it also names a gate basis to keep.",
     {"net": _net("Optional cone root whose depth is the cost; omit for the whole design."),
      "target": {"type": "integer", "description": "Optional maximum depth to reach."},
      "basis": {"type": "string", "enum": ["nand_not", "nor_not", "and_not", "and_or_not"],
                "description": "Gate basis the result must stay inside, when the request names one."},
      "basis_cone": _net("Optional cone the basis constraint applies to; omit when it applies to the whole netlist.")}, []),
    ("optimize_depth_all", "Optimize every output cone exceeding a target depth.", {"target": {"type": "integer"}}, ["target"]),
    ("optimize_constrained", "Closed-loop optimize a cone (or whole design) to satisfy a maximum logic depth AND minimize gate count at once, preserving equivalence. Use for compound requests like 'optimize the cone of h so depth <= 5 and the gate count is minimized'.",
     {"cone_of": _net("Optional output/net whose cone to optimize; omit for the whole design."),
      "target": {"type": "integer", "description": "Maximum allowed logic depth."},
      "minimize": {"type": "boolean", "description": "Also minimize gate count (default true)."}},
     []),
    ("reconnect_pin", "Reconnect a named gate input pin only if equivalence is preserved.",
     {"gate": _net("Gate instance."), "pin": _net("Pin name."), "net": _net("New signal.")}, ["gate", "pin", "net"]),
    ("equiv_previous", "Formally compare current design with the immediately pre-transformation snapshot.", {}, []),
    ("last_change", "Report an added/removed/modified/floating count from the last operation.",
     {"kind": {"type": "string", "enum": ["added", "removed", "modified", "floating"]},
      "type": {"type": "string", "enum": GATE_TYPES}}, ["kind"]),
    ("openroad_check", "Run technology-aware OpenROAD design setup and floating-net checks. Requires configured LEF and Liberty files.",
     {}, []),
    ("openroad_timing", "Run an OpenROAD/OpenSTA timing plan: check setup, report timing checks, WNS and TNS. Requires configured LEF and Liberty; SDC is recommended.",
     {}, []),
    ("openroad_status", "Report whether the OpenROAD executable and required technology files are configured and available.",
     {}, []),
]


def _anthropic_tools():
    tools = [{"name": n, "description": d,
              "input_schema": {"type": "object", "properties": props, "required": req}}
             for n, d, props, req in TOOL_SPECS]
    # Prompt-cache the (large, static) tool schema: marking the final tool caches
    # the whole tools block + system prompt, so repeated routing calls within a
    # testcase reuse it (lower latency and input-token cost; 5-min TTL).
    if tools:
        tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}
    return tools


def _openai_tools():
    # The same internal EDA interface rendered in OpenAI's function-tool schema.
    return [{"type": "function",
             "function": {"name": n, "description": d,
                          "parameters": {"type": "object", "properties": props, "required": req}}}
            for n, d, props, req in TOOL_SPECS]


def _backoff(attempt, retry_after=None):
    if retry_after and str(retry_after).strip().replace(".", "", 1).isdigit():
        return min(float(retry_after), BACKOFF_CAP)
    return min(2.0 ** attempt, BACKOFF_CAP) + random.uniform(0, 0.5)


def _remaining(deadline):
    return None if deadline is None else deadline - time.monotonic()


def _post(url, headers, body, timeout, deadline=None):
    data = json.dumps(body).encode()
    last_exc = None
    for attempt in range(MAX_RETRIES):
        # Never let a single socket outlive the overall request budget.
        left = _remaining(deadline)
        if left is not None:
            if left <= 0:
                break
            timeout = min(timeout, left)
        req = urllib.request.Request(url, data=data,
                                     headers={**headers, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last_exc = e
            if e.code in RETRY_STATUS and attempt < MAX_RETRIES - 1:
                ra = e.headers.get("Retry-After") if e.headers else None
                delay = _backoff(attempt, ra)
                if (_remaining(deadline) or delay + 1) <= delay:
                    break
                time.sleep(delay)
                continue
            raise
        except urllib.error.URLError as e:
            last_exc = e
            if attempt < MAX_RETRIES - 1:
                delay = _backoff(attempt)
                if (_remaining(deadline) or delay + 1) <= delay:
                    break
                time.sleep(delay)
                continue
            raise
    if last_exc:
        raise last_exc


def _system_prompt(context):
    if context:
        return LLM_ROUTER_PROMPT + "\n\nSession context (current design state):\n" + context
    return LLM_ROUTER_PROMPT


def _route_anthropic(config, text, timeout, deadline=None, context=None, temperature=None):
    body = {
        "model": config.anthropic_model,
        "max_tokens": config.max_output_tokens,
        "temperature": config.temperature if temperature is None else temperature,
        "system": _system_prompt(context),
        "messages": [{"role": "user", "content": text}],
        "tools": _anthropic_tools(),
        "tool_choice": {"type": "any"},
    }
    data = _post("https://api.anthropic.com/v1/messages",
                 {"x-api-key": config.anthropic_key, "anthropic-version": "2023-06-01"},
                 body, timeout, deadline)
    for block in data.get("content", []):
        if block.get("type") == "tool_use":
            return validate_tool_call(
                {"intent": block["name"], "args": block.get("input") or {}},
                TOOL_SPECS,
            )
    return None


def _route_openai(config, text, timeout, deadline=None, context=None, temperature=None):
    body = {
        "model": config.openai_model,
        "max_tokens": config.max_output_tokens,
        "temperature": config.temperature if temperature is None else temperature,
        "messages": [
            {"role": "system", "content": _system_prompt(context)},
            {"role": "user", "content": text},
        ],
        "tools": _openai_tools(),
        "tool_choice": "required",
    }
    data = _post("https://api.openai.com/v1/chat/completions",
                 {"Authorization": f"Bearer {config.openai_key}"}, body, timeout, deadline)
    for choice in data.get("choices", []):
        message = choice.get("message") or {}
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            try:
                args = json.loads(function.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = {}
            result = validate_tool_call(
                {"intent": function.get("name"), "args": args if isinstance(args, dict) else {}},
                TOOL_SPECS,
            )
            if result is not None:
                return result
    return None


def route_with_llm(config, text: str, timeout: int = DEFAULT_TIMEOUT,
                   context: str | None = None, budget: float | None = None):
    """Map a natural-language request onto one EDA tool call via the configured LLM.

    Both contest LLMs are supported and selected by the config's ``provider`` field
    (each is graded as a separate case): Anthropic Claude 4.5 Haiku and OpenAI
    GPT-4o mini. ``context`` carries optional short-term session memory (e.g. a
    summary of the previous transformation) so the otherwise-stateless planner can
    route follow-up questions; ``budget`` caps the total wall-clock time this routing
    decision may cost. Returns {"intent": name, "args": {...}} or None if no
    LLM is configured/reachable or the response could not be validated, in which case
    the caller falls back to the deterministic regex router.
    """
    provider = config.provider
    budget = budget or LLM_TOTAL_BUDGET
    deadline = time.monotonic() + budget
    timeout = min(timeout, budget)
    if provider == "anthropic" and config.anthropic_key:
        call = _route_anthropic
    elif provider == "openai" and config.openai_key:
        call = _route_openai
    else:
        return None
    # The model occasionally returns a malformed / invalid tool call for a request
    # it normally handles (non-determinism, even at temperature 0). Retry a few times
    # before deferring to the regex fallback; later attempts add a little temperature
    # so a flaky reply is likely to vary and recover. Bounded by the LLM time budget.
    for attempt in range(ROUTE_ATTEMPTS):
        remaining = _remaining(deadline)
        if remaining is not None and remaining <= 0:
            break
        temperature = config.temperature if attempt == 0 else max(0.5, config.temperature)
        try:
            result = call(config, text, timeout, deadline, context, temperature)
        except Exception:
            result = None
        if result is not None:
            return result
    return None
