from __future__ import annotations

import re


GATE_TYPES = ["and", "or", "nand", "nor", "not", "buf", "buffer", "xor", "xnor", "dff"]


def _path(text: str):
    match = re.search(r"([A-Za-z0-9_./\\-]+\.v)\b", text, re.I)
    return match.group(1) if match else ""


def _tokens(text: str):
    return re.findall(r"(?<!\w)[A-Za-z_][A-Za-z0-9_$]*(?:\[\d+\])?(?!\w)", text)


def _quoted_idents(text: str):
    """Identifiers explicitly wrapped in quotes/backticks are unambiguous net
    references even when they are plain alphabetic names (e.g. 'flag', `clk_en`)."""
    return {m.group(1) for m in re.finditer(
        r"['\"`]([A-Za-z_][A-Za-z0-9_$]*(?:\[\d+\])?)['\"`]", text)}


def _nets(text: str):
    stop = {
        "this", "please", "determine", "verify", "list", "find", "replace", "insert",
        "does", "every", "signal", "signals", "wire", "output", "input", "primary",
        "path", "paths", "node", "gate", "gates", "from", "to", "while", "avoiding",
        "avoid", "traverse", "through", "originating", "terminating", "connecting",
        "exists", "whether", "between", "internal", "logic", "cone", "clock",
    }
    quoted = _quoted_idents(text)
    return [
        token for token in _tokens(text)
        if token.lower() not in stop
        and (re.search(r"\d", token) or token.startswith("_")
             or token.startswith("renamed_") or token in quoted)
    ]


# Longest-first: a bare-word scan must try NAND before AND and XNOR before NOR,
# or every mention of the longer type also answers to the shorter one.
_TYPE_SCAN_ORDER = ("xnor", "nand", "nor", "xor", "buffer", "dff", "buf", "and", "or", "not")
_TYPE_QUALIFIED = re.compile(
    r"\b(xnor|nand|nor|xor|buffer|buf|dff|and|or|not)[- ]?(?:gate|gates|instance|instances)\b")


def _gate_type(text: str):
    """The primitive type a request is about.

    A type word directly qualifying "gate(s)" is unambiguous and is preferred:
    scanning for bare words alone read the English "and" in "...with their input
    and output signals" as an AND gate, and the "or" in "constant inputs (0 or
    1)" as an OR gate, so a question about NAND gates was answered about a
    different type entirely."""
    lower = text.lower()
    match = _TYPE_QUALIFIED.search(lower)
    if match:
        return "buf" if match.group(1) == "buffer" else match.group(1)
    for typ in _TYPE_SCAN_ORDER:
        if re.search(r"\b" + typ + r"s?\b", lower):
            return "buf" if typ == "buffer" else typ
    return None


def _const_filter(lower: str):
    """Which constant input a "report gates with a constant input" request means.

    "any" covers the phrasings that accept either value -- "with constant inputs
    (0 or 1)" -- which previously produced no filter at all, so the answer listed
    every gate of that type instead of the ones actually tied to a constant."""
    if "constant 0" in lower or "constant-0" in lower or "1'b0" in lower:
        return "1'b0"
    if "constant 1" in lower or "constant-1" in lower or "1'b1" in lower:
        return "1'b1"
    if "constant input" in lower or "constant inputs" in lower or "tied to constant" in lower:
        return "any"
    return None


def _limit(text: str, default=4):
    match = re.search(
        r"(?:at most|maximum|max fanout|more than|greater than|less than or equal to|<=|"
        r"depth of|depth)\s*(\d+)", text, re.I)
    return int(match.group(1)) if match else default


def _conditions(text: str):
    """Extract 'signal=value' guard conditions from free text such as
    'req is 1 and busy is 0' or 'req=1, busy=0' -> 'req=1,busy=0'."""
    pairs = []
    for match in re.finditer(
        r"([A-Za-z_]\w*(?:\[\d+\])?)\s*(?:=|is|equals)\s*(1'b1|1'b0|high|low|true|false|1|0)\b",
        text, re.I,
    ):
        signal, raw = match.group(1), match.group(2).lower()
        if signal.lower() in {"is", "when", "and", "output", "signal", "it"}:
            continue
        value = "1" if raw in {"1", "1'b1", "high", "true"} else "0"
        pairs.append(f"{signal}={value}")
    return ",".join(pairs)



# --- optimization requests -------------------------------------------------
# The contest states the objective explicitly ("The cost function is ...") and
# states any structural constraint separately ("ensuring the netlist remains
# NAND and NOT only"). Parsing the two apart matters: the constraint names a
# gate basis, but the *operation* being asked for is the optimization. Matching
# on the basis alone turns "minimize depth, keep it NAND/NOT" into a rewrite
# that is already satisfied -- a no-op that scores zero on the cost function.

OPT_VERBS = ("optimize", "optimise", "optimization", "optimisation", "minimize",
             "minimise", "reduce", "restructure", "rebalance", "balance", "shorten")

DEPTH_WORDS = ("depth", "critical path", "logic level", "levels deep", "path length")

_IDENT = r"([A-Za-z_][A-Za-z0-9_$]*(?:\[\d+\])?)"

# A trailing constraint is introduced by one of these; splitting on them keeps a
# cone named inside the constraint clause from being read as the cost's cone.
_CLAUSE_SPLIT = re.compile(
    r"\bwhile\b|\bensuring\b|\bensure\b|\bkeeping\b|\bkeep\b|\bmake sure\b|\bso that\b|[.;]",
    re.I)


def _cone_root(text: str):
    """The net a request scopes itself to, e.g. 'the cone of n12[0]'."""
    match = (re.search(r"\bcone of (?:the )?(?:output |signal |net |wire )?" + _IDENT, text, re.I)
             or re.search(r"\boutput " + _IDENT, text, re.I))
    return match.group(1) if match else None


def _basis(text: str):
    """The gate basis a phrase restricts the netlist to, if it names one.

    Ordered longest-first: the standalone word 'and' inside 'NAND and NOT' must
    not be mistaken for the AND/NOT basis."""
    l = text.lower()
    if re.search(r"\bnand\b[^.]{0,24}\bnot\b|\bnand\s*/\s*not\b|nand[- ]only", l):
        return "nand_not"
    if re.search(r"\bnor\b[^.]{0,24}\bnot\b|\bnor\s*/\s*not\b|nor[- ]only", l):
        return "nor_not"
    if re.search(r"\band\b[^.]{0,10}\bor\b[^.]{0,10}\bnot\b", l):
        return "and_or_not"
    if re.search(r"\band\b[^.]{0,24}\bnot\b|\band\s*/\s*not\b", l):
        return "and_not"
    return None


def _basis_constraint(text: str):
    """(basis, cone) for a 'keep it NAND/NOT only' clause, or (None, None).

    The cone is the scope the basis must hold over -- often a different scope
    from the one being optimized."""
    for clause in _CLAUSE_SPLIT.split(text):
        basis = _basis(clause)
        if not basis:
            continue
        lowered = clause.lower()
        if "cone" not in lowered and re.search(r"\b(netlist|design|entire|whole)\b", lowered):
            return basis, None
        return basis, _cone_root(clause)
    return None, None


def _cost_function(text: str):
    """(objective, cone) from the explicit 'The cost function is ...' clause."""
    match = re.search(r"cost function is (?:the )?([^.;]+)", text, re.I)
    if not match:
        return None, None
    clause = match.group(1)
    cone = _cone_root(clause)
    lowered = clause.lower()
    if "gate count" in lowered or "number of gates" in lowered or "area" in lowered:
        return "gates", cone
    if "depth" in lowered or "level" in lowered:
        return "depth", cone
    return None, cone


def _route_optimization(s: str, l: str):
    """Route a cost-function optimization request, or return None."""
    if not any(verb in l for verb in OPT_VERBS):
        return None
    objective, cost_cone = _cost_function(s)
    if "for each output with depth greater than" in l:
        return {"intent": "optimize_depth_all", "args": {"target": _limit(s)}}
    if objective != "depth" and not any(word in l for word in DEPTH_WORDS):
        return None
    target = _limit(s, None)
    if target is not None and ("gate count" in l or ("gate" in l and "minim" in l)):
        return {"intent": "optimize_constrained", "args": {
            "cone_of": cost_cone or (_cone_root(s) if "cone" in l else None),
            "target": target,
            "minimize": True,
        }}
    basis, basis_cone = _basis_constraint(s)
    scope = cost_cone
    if scope is None and "cone" in l and basis_cone is None:
        scope = _cone_root(s)
    if scope is None and objective is None:
        # No cost-function clause to scope the objective, so an explicitly named
        # signal ("restructure n10 to a target depth of 4") is the scope. With a
        # cost clause present it is authoritative and a bare net is ignored.
        named = [n for n in _nets(s) if n != basis_cone]
        scope = named[-1] if named else None
    return {"intent": "optimize_depth", "args": {
        "net": scope,
        "target": target,
        "basis": basis,
        "basis_cone": basis_cone,
    }}


def route(text: str, config=None):
    s = text.strip()
    l = s.lower()
    nets = _nets(s)

    # Session and I/O.
    case = re.search(r"case name is\s+'?([A-Za-z0-9_-]+)'?", s, re.I) or re.search(r"testcase\s+'?([A-Za-z0-9_-]+)'?", s, re.I)
    if "beginning" in l and ("testcase" in l or "case" in l):
        return {"intent": "begin", "args": {"case": case.group(1) if case else None}}
    if re.search(r"\b(load|read)\b", l) and ".v" in l:
        return {"intent": "load_design", "args": {"path": _path(s)}}
    if (re.search(r"\bwrite\b", l) or "output file" in l) and ".v" in l:
        return {"intent": "write_design", "args": {"path": _path(s)}}

    # Optional external engines.
    if "yosys" in l and ("status" in l or "available" in l):
        return {"intent": "yosys_status", "args": {}}
    if "openroad" in l and ("available" in l or "status" in l or "configured" in l):
        return {"intent": "openroad_status", "args": {}}
    if "openroad" in l and ("timing" in l or "wns" in l or "tns" in l):
        return {"intent": "openroad_timing", "args": {}}
    if "openroad" in l and ("check" in l or "validate" in l or "floating" in l):
        return {"intent": "openroad_check", "args": {}}

    # Follow-up counts must precede generic gate counts.
    if "how many" in l and any(word in l for word in ("added", "eliminated", "removed", "merged")):
        kind = "added" if "added" in l else "removed" if "removed" in l or "eliminated" in l else "modified"
        return {"intent": "last_change", "args": {"kind": kind, "type": _gate_type(s)}}
    if "how many floating signals" in l:
        return {"intent": "last_change", "args": {"kind": "floating"}}
    if "how many flip-flops" in l and ("enable" in l or "hold" in l):
        return {"intent": "dff_enable", "args": {"count_only": True}}

    # Transformations, from most specific to broadest.
    if "replace" in l and "found buffer" in l and "and gate" in l:
        ctrl = nets[-1] if nets else "_gc_ctrl"
        return {"intent": "replace_found_buffers_with_and", "args": {"ctrl": ctrl}}
    if "insert" in l and "and gate" in l and "buffer" in l:
        substring = re.search(r"(?:includes|contains|matching)\s+'?([A-Za-z0-9_$_.-]+)'?", s, re.I)
        return {"intent": "insert_and_before_buffers", "args": {
            "name_contains": substring.group(1) if substring else None,
            "ctrl": nets[-1] if nets else "_gc_ctrl",
        }}
    if "dedicated buffer" in l or ("each load" in l and "buffer" in l):
        return {"intent": "buffer_each_load", "args": {"net": nets[-1] if nets else ""}}
    if "fanout optimization" in l:
        return {"intent": "buffer_high_fanout", "args": {"max": _limit(s), "net": None}}
    if "buffer" in l and ("fanout" in l or "fan-out" in l or "loads per driver" in l or "drives more than" in l):
        signal = next((n for n in nets if not n.isdigit()), None)
        return {"intent": "buffer_high_fanout", "args": {"max": _limit(s), "net": signal}}
    if "nand" in l and ("one input tied to constant 1" in l or "with one input tied to" in l) and ("inverter" in l or "replace" in l):
        return {"intent": "simplify_nand", "args": {}}
    if "simplify" in l and ("constant" in l or "reported" in l) and "gate" in l:
        return {"intent": "simplify_constants", "args": {"type": _gate_type(s)}}
    # Before the basis rewrites: a request that names a basis *and* asks for an
    # optimization is an optimization with a constraint, not a rewrite.
    optimization = _route_optimization(s, l)
    if optimization:
        return optimization
    if "xnor" in l and "nor" in l and any(word in l for word in ("convert", "replace", "rewrite")):
        return {"intent": "convert_basis", "args": {"basis": "nor_not", "only_type": "xnor"}}
    if ("xor" in l and "4-nand" in l) or ("xor" in l and "4 nand" in l):
        return {"intent": "convert_basis", "args": {"basis": "nand_not", "only_type": "xor"}}
    if "decompose" in l and "xor" in l and "and" in l and "or" in l:
        return {"intent": "convert_basis", "args": {"basis": "and_not", "only_type": "xor", "cone_of": nets[-1] if nets else None}}
    # More specific than the whole-cone basis rules below: only the OR gates were
    # named, so only they may be rewritten.
    if "or gate" in l and "nand" in l and "not" in l and any(word in l for word in ("replace", "built", "rewrite")):
        return {"intent": "replace_or", "args": {"cone_of": _cone_root(s) if "cone" in l else None}}
    if ("nand and not" in l or "nand/not" in l) and any(word in l for word in ("restructure", "remap", "only", "built")):
        return {"intent": "convert_basis", "args": {"basis": "nand_not", "cone_of": nets[-1] if "cone" in l and nets else None}}
    if ("nor and not" in l or "nor/not" in l) and any(word in l for word in ("restructure", "convert", "only")):
        return {"intent": "convert_basis", "args": {"basis": "nor_not", "cone_of": nets[-1] if "cone" in l and nets else None}}
    if ("and and not" in l or "and/not" in l) and any(word in l for word in ("reconstruct", "using only", "only")):
        return {"intent": "convert_basis", "args": {"basis": "and_not", "cone_of": nets[-1] if "cone" in l and nets else None}}
    if "back-to-back inverter" in l or "not followed by not" in l:
        return {"intent": "remove_double_not", "args": {}}
    if "inverter followed by buffer" in l:
        return {"intent": "replace_not_buf", "args": {}}
    if any(word in l for word in ("dangling", "unused gate", "unused logic", "unused wire", "prune the netlist", "floating nodes", "do not contribute")) and any(word in l for word in ("remove", "trim", "prune", "delete", "eliminate", "sweep")):
        return {"intent": "remove_dangling", "args": {}}
    if "structural duplicate" in l or ("functionally equivalent" in l and "merge" in l) or "redundant gates" in l:
        return {"intent": "optimize", "args": {}}
    if "reduce gate count" in l or "optimize gate count" in l:
        return {"intent": "optimize", "args": {"cone_of": nets[-1] if "cone" in l and nets else None}}
    if "rename gate" in l or "identifier of gate" in l:
        match = re.search(r"(?:rename gate|identifier of gate)\s+(\w+)\s+to\s+(\w+)", s, re.I)
        return {"intent": "rename_gate", "args": {"old": match.group(1), "new": match.group(2)}} if match else {"intent": "unsupported", "args": {}}
    if any(phrase in l for phrase in ("rename wire", "identifier of wire", "rename internal signal", "name of signal")) and " to " in l:
        match = re.search(r"(?:rename wire|identifier of wire|internal signal|name of signal)\s+([\w$\[\]]+)\s+to\s+([\w$\[\]]+)", s, re.I)
        return {"intent": "rename_net", "args": {"old": match.group(1), "new": match.group(2)}} if match else {"intent": "unsupported", "args": {}}
    if "reconnect" in l and "pin" in l:
        # The target signal follows "to"; a lazy wildcard used to stop on the
        # word "to" itself and reconnect the pin to a net literally named "to".
        match = re.search(
            r"pin\s+(\w+)\s+of\s+gate\s+(\w+)\s+to\s+"
            r"(?:the\s+)?(?:internal\s+|new\s+|existing\s+)?(?:signal|net|wire|output)?\s*"
            r"([A-Za-z_]\w*(?:\[\d+\])?)", s, re.I)
        if not match:
            match = re.search(r"gate\s+(\w+)\s+pin\s+(\w+)\s+to\s+(?:signal\s+)?([A-Za-z_]\w*(?:\[\d+\])?)", s, re.I)
            if match:
                return {"intent": "reconnect_pin", "args": {"gate": match.group(1), "pin": match.group(2), "net": match.group(3)}}
            return {"intent": "unsupported", "args": {}}
        return {"intent": "reconnect_pin", "args": {"pin": match.group(1), "gate": match.group(2), "net": match.group(3)}}

    # Equivalence and functional analysis.
    if "pre-transformation" in l and "equivalent" in l:
        return {"intent": "equiv_previous", "args": {}}
    if ("current" in l or "transformed" in l or "still" in l) and ("original" in l or "last loaded" in l) and ("equivalent" in l or "equivalence" in l):
        return {"intent": "equiv_original", "args": {}}
    if "functional equivalence" in l and ("original" in l or "loaded" in l):
        return {"intent": "equiv_original", "args": {}}
    if "nand(a, b)" in l or ("pair of internal signals" in l and "nand" in l):
        return {"intent": "find_nand_pair", "args": {"target": nets[-1] if nets else ""}}
    if ("signals" in l or "internal" in l or "identical logic values" in l) and ("functionally equivalent" in l or "identical logic values" in l or "functional equivalence between" in l):
        return {"intent": "signal_equiv", "args": {"a": nets[-2], "b": nets[-1]}} if len(nets) >= 2 else {"intent": "unsupported", "args": {}}
    if "symmetric with respect" in l:
        return {"intent": "symmetry", "args": {"output": nets[-3], "a": nets[-2], "b": nets[-1]}} if len(nets) >= 3 else {"intent": "unsupported", "args": {}}
    if "only when" in l and ("assert" in l or "high" in l or " is 1" in l or "equal" in l):
        match = re.search(r"(?:output|signal)\s+([A-Za-z_]\w*(?:\[\d+\])?)", s, re.I)
        head, _, tail = s.partition("only when")
        output = match.group(1) if match else next((n for n in _nets(head) if n), "")
        condition = _conditions(tail)
        relation = "iff" if ("exactly when" in l or "if and only if" in l or "iff" in l) else "only_when"
        if output and condition:
            return {"intent": "property_check", "args": {"output": output, "condition": condition, "relation": relation}}
    if ("always 0" in l or "always zero" in l or "always 1" in l or "always one" in l):
        value = "1'b1" if "always 1" in l or "always one" in l else "1'b0"
        return {"intent": "signal_const", "args": {"net": nets[-1] if nets else "", "val": value}}

    # Graph/path/depth analysis.
    if "register-to-register paths" in l:
        return {"intent": "register_paths", "args": {}}
    if "paths of length 0" in l or "direct wire connections from pi to po" in l:
        return {"intent": "direct_paths", "args": {}}
    if "articulation points" in l:
        return {"intent": "articulation", "args": {"src": nets[-2], "dst": nets[-1]}}
    if "is a cut" in l or ("wire" in l and " cut between" in l):
        return {"intent": "cut_check", "args": {"net": nets[0] if nets else ""}}
    if ("every path" in l or "all paths" in l) and "pass" in l:
        return {"intent": "all_paths_pass", "args": {"src": nets[-3], "dst": nets[-2], "must": nets[-1]}} if len(nets) >= 3 else {"intent": "unsupported", "args": {}}
    if "avoid" in l or "does not traverse" in l or "does not pass through" in l:
        return {"intent": "path_avoid", "args": {"src": nets[-3], "dst": nets[-2], "avoid": nets[-1]}} if len(nets) >= 3 else {"intent": "unsupported", "args": {}}
    if any(phrase in l for phrase in ("list every path", "enumerate", "complete enumeration", "find all combinational paths")) and "path" in l:
        return {"intent": "enumerate_paths", "args": {"src": nets[-2], "dst": nets[-1]}} if len(nets) >= 2 else {"intent": "unsupported", "args": {}}
    if "path exist" in l or ("combinational path" in l and "exist" in l) or "depend on input" in l:
        if "depend on input" in l:
            return {"intent": "path_exists", "args": {"src": nets[-1], "dst": nets[-2]}}
        return {"intent": "path_exists", "args": {"src": nets[-2], "dst": nets[-1]}} if len(nets) >= 2 else {"intent": "unsupported", "args": {}}
    if "maximum-depth path" in l:
        return {"intent": "gate_on_max_path", "args": {"gate": nets[-1] if nets else ""}}
    if "dff d-pin" in l or "dff d pin" in l:
        return {"intent": "max_depth_dff", "args": {}}
    if "register-to-register" in l and "depth" in l:
        return {"intent": "max_reg_depth", "args": {}}
    if "outputs have a logic depth greater than" in l:
        return {"intent": "outputs_depth_gt", "args": {"threshold": _limit(s)}}
    if "cone" in l and ("more than" in l or "greater than" in l) and "gate" in l:
        return {"intent": "outputs_cone_size_gt", "args": {"threshold": _limit(s)}}
    if any(phrase in l for phrase in ("maximum logic depth", "maximum combinational depth", "maximum combinational logic depth", "longest combinational path depth", "critical path depth", "depth of the cone", "maximum depth")):
        return {"intent": "max_depth", "args": {"src": nets[-2] if len(nets) >= 2 else None, "dst": nets[-1] if nets else None}}
    if (re.search(r"(deepest|largest|biggest)\s+(fanin|fan-in)(\s+logic)?\s+cone", l)
            or re.search(r"(deepest|largest|biggest)\s+(logic\s+)?cone", l)):
        # "Which output (n7 or n8) has ..." narrows the comparison to a shortlist.
        inside = s[s.find("(") + 1:s.find(")")] if "(" in s and ")" in s else ""
        listed = [n for n in re.findall(_IDENT, inside)
                  if n.lower() not in {"or", "and", "vs", "versus"}]
        return {"intent": "deepest_output", "args": {
            "by": "cone" if ("largest" in l or "biggest" in l) else "depth",
            "among": ",".join(listed) or None,
        }}

    # Cone, connectivity, and reporting.
    if "number of each gate type in the cone" in l or "gate type in the cone" in l:
        return {"intent": "cone_counts", "args": {"net": nets[-1]}}
    if "shared between the fanin cones" in l:
        return {"intent": "shared_fanin", "args": {"a": nets[-2], "b": nets[-1]}}
    if "boolean equation" in l or "boolean function" in l or "logic expression" in l or "write the logic expression" in l:
        return {"intent": "boolean_expression", "args": {"net": nets[-1] if nets else ""}}
    if "type of gate" in l and "pin connections" in l:
        return {"intent": "gate_info", "args": {"gate": nets[-1] if nets else ""}}
    if "connected to the output of" in l or "successors of gate" in l:
        return {"intent": "direct_fanout", "args": {"point": nets[-1] if nets else ""}}
    if "number of gates driven by" in l:
        return {"intent": "direct_fanout", "args": {"point": nets[-1] if nets else ""}}
    if "currently driven by signal" in l or "connect to the renamed signal" in l:
        point = nets[-1] if nets else "renamed_sig"
        return {"intent": "direct_fanout", "args": {"point": point}}
    if "fanout of primary input" in l and "list" in l:
        return {"intent": "direct_fanout", "args": {"point": nets[-1]}}
    if "maximum fanout of" in l:
        return {"intent": "signal_fanout", "args": {"net": nets[-1]}}
    if "highest fanout" in l and "primary input" in l:
        return {"intent": "highest_fanout_input", "args": {}}
    if "transitive fanout" in l or "reachable from" in l:
        return {"intent": "reachable_gates", "args": {"net": nets[-1]}}
    if "transitive fanin cone" in l:
        return {"intent": "fanin_list", "args": {"net": nets[-1]}}
    if "fanin logic cone" in l and "list all gates" in l:
        return {"intent": "fanin_list", "args": {"net": nets[-1]}}
    if "gates are in the" in l and "cone" in l or "gates are in the fanin cone" in l:
        return {"intent": "fanin_count", "args": {"net": nets[-1]}}
    if "same clock" in l:
        return {"intent": "same_clock", "args": {"dff1": nets[-2], "dff2": nets[-1]}}
    if "flip-flops driven by clock" in l:
        return {"intent": "ffs_by_clock", "args": {"clock": nets[-1]}}
    if "d input logic" in l and ("enable" in l or "hold" in l):
        return {"intent": "dff_enable", "args": {"count_only": False}}
    if "floating inputs" in l or "unconnected output ports" in l:
        return {"intent": "floating_check", "args": {}}
    if "dangling gates" in l and "remove" not in l:
        return {"intent": "dangling_check", "args": {}}

    # Generic gate searches/counts last.
    if "count all the gates" in l or "broken down by gate type" in l or "total gate count" in l:
        return {"intent": "gate_counts", "args": {}}
    if "primary inputs and outputs" in l or "primary inputs and primary outputs" in l:
        return {"intent": "pio_count", "args": {}}
    if "primary inputs" in l and "bit widths" in l:
        return {"intent": "port_widths", "args": {"kind": "input"}}
    if "primary outputs" in l and "bit widths" in l:
        return {"intent": "port_widths", "args": {"kind": "output"}}
    if "how many" in l and "gates" in l and _gate_type(s):
        return {"intent": "type_count", "args": {"type": _gate_type(s)}}
    if any(word in l for word in ("find", "list", "report")) and "gate" in l:
        substring = re.search(r"(?:includes|contains|substring)\s+'?([A-Za-z0-9_$_.-]+)'?", s, re.I)
        return {"intent": "find_gates", "args": {
            "type": _gate_type(s),
            "name_contains": substring.group(1) if substring else None,
            "cone_of": nets[-1] if "cone" in l and nets else None,
            "const": _const_filter(l),
        }}
    return {"intent": "unsupported", "args": {}}
