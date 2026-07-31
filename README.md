# Final Project Report — LLM-Assisted Netlist Exploration and Transformation

**Course:** SoC Verification (SOCV) — Final Project — **Team 6**
**Problem:** ICCAD 2026 Contest **Problem A** — *LLM-Assisted Netlist Exploration and Transformation* (Cadence Design Systems). Contest executable: `cada1056_alpha`.

> This `README.md` **is** the project report.

---

## 1. Group Members

| Name | E-mail | Role |
|------|--------|------|
| 楊孟儒 (Max Yang) | maxyang0624@gmail.com | Engine, agent/router, verification |
| 詹宇翔 (Chan Yu Hsiang) | daniel991506@gmail.com | Parser, transforms, testing |


SOCV final project, **Team 6** (contest team `cada1056`). Per-member contributions are recorded in [`eval.txt`](eval.txt).

---

## 2. How to Compile, Run, and Test

No compilation is required — the system is **pure Python 3.11 standard library** (see [`requirements.txt`](requirements.txt)). It uses **Yosys (which bundles ABC)** as an external backend for optimization and equivalence checking. Per the submission rules, the binaries are **not redistributed in this repo** — only the license notices and `share/techmap.v` are kept under [`tools/yosys/`](tools/yosys/). Install Yosys once:

```sh
# any ONE of these puts `yosys` and `yosys-abc` on your PATH:
sudo apt-get install -y yosys      # Debian / Ubuntu
#   or:  brew install yosys         # macOS
#   or:  download the OSS CAD Suite # github.com/YosysHQ/oss-cad-suite-build
yosys -V                            # verify (developed against 0.54; >= 0.36 is fine)
```

The default [`config.example.yaml`](config.example.yaml) resolves `yosys` from your `PATH`; set `yosys.binary` to an absolute path if it lives elsewhere. Analysis and structural transforms run without Yosys — only optimization and the formal-equivalence proof require it.

### 2.1 Configure

Copy the example config and add your key (`config.yaml` is gitignored, so keys are never committed):

```sh
cp config.example.yaml config.yaml
# edit config.yaml: set provider + the matching api_key
```

`provider` selects the LLM that drives the agent front-end. **Each LLM is graded as a separate case**, so both are supported:

```yaml
provider: "anthropic"          # or "openai"
anthropic:
  api_key: "sk-ant-..."
  model: "claude-haiku-4-5"    # honored as-is; default snapshot if omitted
openai:
  api_key: "sk-..."
  model: "gpt-4o-mini"
```

### 2.2 Run

```sh
chmod +x cada1056_alpha
./cada1056_alpha -config config.yaml < testcase/test01/prompt.txt
```

The program reads **one natural-language request per stdin line** and emits a framed response to stdout **and** to `<case_name>.log`:

```text
#RESPONSE <id>
...answer...
#END <id>
```

The evaluation harness invokes it exactly as `./cada1056_alpha -config <config_file_path>`. For submission it can be packaged self-contained with PyInstaller inside a Docker image (permitted per the contest Q&A).

### 2.3 Test

```sh
# Unit + integration suite (includes real Yosys/ABC + SAT checks; needs yosys on PATH)
python3 -m unittest -v tests.test_alpha

# End-to-end public cases (explicit names required; never defaults to all)
python3 tests/run_public_cases.py test28 test40
```

---

## 3. Key Research Contributions

1. **A correctness-first LLM-to-EDA agent.** Natural-language requests are mapped to **exactly one validated, typed EDA operation**. The LLM may *only* select a tool from a fixed schema with checked arguments — it can never emit shell, Tcl, Python, or Verilog. [`plan_validator.py`](src/agent/plan_validator.py) is the trust boundary between a non-deterministic model and deterministic execution.
2. **Dual-provider, LLM-first routing graded per LLM.** Both contest models — **Claude 4.5 Haiku** and **GPT-4o mini** — drive the same internal interface ([`llm_client.py`](src/agent/llm_client.py)) as the **primary planner**; a deterministic regex router is the **offline fallback** (used when no LLM is configured/reachable or it declines). Routing is validated on a 178-prompt gold set (strict intent + argument scoring): **~94% intent / ~92% strict** accuracy.
3. **An authoritative in-house gate-level EDA engine.** Primitive-level graph analysis (cones, depth, paths, articulation/cut nets, clock domains, Boolean expressions) and equivalence-preserving rewrites (fanout buffering, gate-basis remap, dangling sweep, depth balancing, structural merge) implemented from scratch over a custom netlist model.
4. **Verification-in-the-loop.** Every risky transform is checked by fast bit-parallel simulation and confirmed by **ABC CEC**. Sequential designs are compared as exact named-state transition relations (`DFF.Q` as state inputs; PO and every D/CK/RN/SN pin as outputs), replacing the former incomplete two-cycle bounded check. On a proven difference the edit is rolled back.
5. **Scalability for adversarial outputs.** Path enumeration is a streaming generator (O(path length) memory) that spills very large literal enumerations to file, matching the contest's "write the full list to a file and return its path" guidance.

---

## 4. Prior Work NOT Counted as Our Contribution

Disclosed in good faith (honor-based, per the report guidelines):

- **Python 3.11 standard library** — the entire implementation language and its modules (`re`, `urllib`, `dataclasses`, `subprocess`, …). No third-party Python packages are used.
- **Yosys 0.54** and **ABC 1.01** — external dependency, unmodified, **installed separately** (the binaries are *not* redistributed here; only the license notices and `share/techmap.v` are kept under [`tools/yosys/`](tools/yosys/)). Used for logic optimization, structural checks, and SAT/`cec` equivalence.
- **OpenROAD / OpenSTA** — *optional, report-only*, external (not bundled). Used only for technology-aware timing/design checks when configured.
- **Claude 4.5 Haiku (Anthropic) and GPT-4o mini (OpenAI)** — external LLM services invoked via their public HTTP APIs; we wrote the client and tool schema, not the models.
- **The ICCAD 2026 Problem A specification, Q&A, and the 40 public testcases** — provided by the organizers.

Everything in [`src/`](src/) (parser, netlist model, graph/analysis/transform/verification engine, router, agent client, session orchestration) and [`tests/`](tests/) is **our own work, written this semester**.

---

## 5. Algorithms

### 5.1 Request lifecycle (flow chart)

```
                         stdin line (one request)
                                  │
                                  ▼
                        SessionState.handle(text)
                                  │
                                  ▼
                 route_with_llm(text)   [LLM-first: the model picks ONE tool]
                 provider: anthropic | openai,  tool_choice forced
                                  │
                    ┌─────────────┴──────────────┐
              tool call                    None / unreachable
                    │                             │
                    ▼                             ▼
        validate_tool_call()            route(text)  [independent semantic reference]
        ── trust boundary ──                        │
        (bad tool / args → reject)                  │
                    └─────────────┬────────────────┘
                                  ▼
                   compare intent + arguments
                    match → LLM plan executes
                  mismatch → reference executes
                                  │
                                  ▼
                      SessionState.execute(intent)
                                  │
              ┌───────────────────┼────────────────────┐
              ▼                    ▼                    ▼
         Analysis             Transform           I/O (load/write)
    (graph traversal,    (mutate netlist, then    (parse / emit
     depth/paths/SAT)     SIM + formal equiv       gate-level Verilog,
                          gate, roll back)         structural round-trip)
                                  │
                                  ▼
                  format_response → stdout + <case>.log
                  plan audit      → <case>.plan.log
```

### 5.2 Routing (LLM-first, regex fallback)

```
function handle(text):
    intent ← route_with_llm(text)           # LLM-first: the model selects one validated tool
    if intent is None:                       # LLM unreachable / declined / no key
        intent ← route(text)                 # deterministic regex fallback (offline)
    if intent is None: intent ← unsupported
    return frame(execute(intent, text))     # "#RESPONSE n … #END n", mirrored to log
```

The model's choice always passes through `validate_tool_call` (the schema trust boundary),
then a routing-level retry recovers a rare malformed reply. A second semantic boundary
compares the validated LLM operation and meaningful arguments with the deterministic
interpretation. A mismatch is recorded and cannot reach the EDA backend; `llm_first`
executes the deterministic reference instead. The separate `<case>.plan.log` records the
prompt, LLM proposal, reference, verdict, selected plan, and response ID without changing
the contest-required stdout protocol.

### 5.3 Combinational logic depth — topological levelization

`DFF.Q is treated as a primary input` (combinational depth only), per the Q&A.

```
function max_logic_depth(N, src?, dst?):
    depth[v] ← 0      for every primary input v and every DFF output v
    for gate g in topological order (edges into DFFs are cut):
        depth[g.output] ← 1 + max(depth[p] for p in g.inputs, p not constant)
    targets ← {dst} if dst else (all primary outputs ∪ all DFF.D nets)
    return max(depth[t] for t in targets)
```

### 5.4 Streaming path enumeration (bounded memory)

```
function iter_paths(N, src, dst):           # Python generator
    reach ← reverse_reachable(dst)          # prune branches that cannot reach dst
    DFS from src, visiting only nodes in reach, no node repeats:
        on reaching dst: yield the current path
# callers stream straight to disk for huge enumerations (no full set in RAM)
```

### 5.5 Gate-basis conversion (correct-by-construction)

```
function convert_to_basis(N, basis ∈ {nand_not, nor_not, and_not}):
    for each gate g (non-DFF) not already in basis:
        rewrite g using the De Morgan expansion for `basis`
        (XOR/XNOR use the standard 4-NAND / 4-NOR construction)
        allocating fresh inverters / auxiliary gates as needed
    # functional equivalence holds by construction
```

### 5.6 Equivalence-preserving transform with a formal gate

```
function apply_transform(op):               # e.g. gate-count optimize, pin reconnect
    before ← clone(design)
    op(design)
    if not simulate_equiv(before, design):  # exhaustive ≤16 PIs, else 2×256 random vectors
        design ← before                     # roll back (simulation disproof)
    else if abc_available:
        if abc_cec_transition_relation(before, design) == NOT_EQUIVALENT:
            design ← before                 # roll back (formal disproof)
    # formal subprocesses are timeout-bounded
```

### 5.7 Functional signatures (signal equivalence, symmetry, constants)

```
function signatures(N):
    B ← primary inputs (+ DFF.Q, unless DFF-init-0 mode)
    if |B| ≤ 16: give each boundary its exact truth-table column   (bit-parallel, sound+complete)
    else:        give each boundary a 256-bit pseudo-random word
    simulate ONCE using Python big-integer bitwise ops
    signals a,b equivalent  ⇔  signature[a] == signature[b]
```

---

## 6. Description of the Algorithms

**Routing.** The LLM is the **primary planner**: it is shown the entire EDA interface as a tool schema and forced to return exactly one call, which is re-validated against the schema before execution — unknown tools, missing required arguments, and wrong scalar types are rejected, so a hallucinated or malicious plan can never reach the engine. A deterministic keyword/regex router ([`router.py`](src/agent/router.py)) is the **offline fallback**, used when no LLM is configured/reachable or it declines (and it served as the baseline in our routing evaluation). The LLM path is hardened by short-term memory (a summary of the previous operation, so stateful follow-ups route correctly), a routing-level retry that recovers a rare malformed reply, and disambiguation hints for look-alike tools. On a 178-prompt gold set with strict intent + argument scoring we measured **~94% intent / ~92% strict** routing accuracy, and confirmed by experiment that best-of-N voting adds nothing over the cheaper retry.

**Graph analysis.** The netlist is a directed graph of primitive gates with cached driver/fanout maps ([`netlist_model.py`](src/parser/netlist_model.py)). Reachability ([`graph.py`](src/engine/graph.py)) treats `DFF.Q` as a traversal boundary, so all depth/path/cone queries are *combinational*. Depth uses Kahn-style topological levelization; path existence/avoidance is DFS with an optional forbidden node; "every path passes through *m*" reduces to *reachable(src→dst)* ∧ ¬*reachable(src→dst avoiding m)*; articulation/cut detection reuses the same avoid-primitive.

**Transformations.** Structural rewrites ([`transform.py`](src/engine/transform.py)) fall into two classes: *correct-by-construction* (basis conversion, OR→NAND/NOT, fanout buffering, dedicated load buffers, double-NOT collapse) and *verified* (gate-count optimization, arbitrary pin reconnect). Persistent session constraints — a global fanout limit, a global gate basis, and per-net fanout limits — are **re-applied after later edits** so an earlier "max fanout ≤ k" or "NAND/NOT only" requirement is never silently broken by a subsequent request.

**Verification.** Two layers. Cheap bit-parallel simulation ([`boolean.py`](src/engine/boolean.py)) is exhaustive up to 16 boundary signals and supplies concrete counterexamples above that. A positive sampled result is not called a proof: [`yosys.py`](src/engine/yosys.py) emits the relevant primitive cone directly as BENCH and invokes **ABC CEC**. This makes internal-signal equivalence, constants, symmetry, combinational-design equivalence, and named-state transition equivalence exact; NAND-pair candidates are signature-filtered and proof-confirmed. Direct BENCH avoids two full Yosys parses and reduced the largest public symmetry proof from about 62 s to 3.5 s on the development host.

**I/O integrity.** On write, the emitted Verilog is re-parsed and checked for a **structural round-trip** (identical module interface and gate set) before the response is returned — catching writer regressions within the 60 s basic-operation budget.

---

## 7. Noticeable Implementation Details

- **Trust boundary.** [`validate_tool_call`](src/agent/plan_validator.py) rejects `run_shell`, raw Tcl, unknown enums, etc. — unit-tested with adversarial inputs (`rm -rf /`).
- **Provider-agnostic agent.** Adding GPT-4o mini meant only a second client function: the schema (`TOOL_SPECS`) and validator are shared verbatim across providers.
- **Latency budget.** The LLM path enforces a hard cumulative wall-clock ceiling across retries/backoff, so even a misrouted basic operation stays under the 60 s limit.
- **DFF semantics (per Q&A).** `DFF.Q` is a combinational boundary; constant/"always-0/1" checks use **DFF initial state 0** and ignore X; `.SN` is the active-low set.
- **Bit-parallel signatures + proof refinement.** Packed truth tables are exact for ≤16 boundaries. Above that, unequal signatures are sound counterexamples; equal signatures are refined by ABC CEC before reporting a universal result.
- **Streaming enumeration.** `iter_paths` / `iter_register_paths` are generators; results >1000 are written to a file whose path is returned, never held whole in RAM.
- **Deterministic backend.** Yosys runs single-threaded (`OMP_NUM_THREADS=1`) with generated, path-sanitized scripts only; no fake production backend.

---

## 8. Testcase Task Audit and Backend Selection

The 40 public cases exercise four progressively harder task groups:

| Cases | Task family | Engine |
|------:|-------------|--------|
| 01–05 | load/write, gate counts, cone/depth/fanout | in-house parser and graph engine |
| 06–20 | reachability, avoid-node paths, literal path enumeration, depth, functional signal comparison | streaming graph algorithms + signature counterexamples + ABC CEC |
| 21–30 | fanout constraints, depth/area restructuring, dangling sweep, renaming, basis conversion, duplicate removal | correctness-by-construction transforms + ABC portfolio |
| 31–40 | mixed stateful sessions, PI/PO/DFF analysis, constants, symmetry, equivalence-to-original, sequential checks | in-house analyses + exact named-state transition CEC |

The audit found five concrete gaps in the earlier flow:

1. “For all inputs” answers above 16 boundaries were only sampled.
2. Sequential equivalence used a two-cycle bounded SAT check, not a complete proof.
3. Source-tree tests required a bundled path that exists only inside the submission archive, even when system Yosys/ABC was available.
4. Optimization retried nearly identical ABC commands and could accept a raw depth gain that disappeared after fanout constraints were reapplied.
5. The NAND-pair query inspected only existing NAND instances rather than arbitrary internal signal pairs.

The integrated solution keeps Yosys for Verilog lowering and JSON import, uses direct
ABC CEC for exact properties/transition relations, and explores stock ABC plus expanded
`resyn2`/`compress2`-style recipes. The synthesis portfolio is capped on large
interactive designs. Global minimum area/depth is NP-hard, so no honest tool can
promise a global optimum for every arbitrary hidden netlist; every committed candidate
is nevertheless checked against the requested constraint and formally compared when
the backend completes.

---

## 9. Experimental Results

Environment: WSL2 (Linux x86-64), Python 3.11, Yosys 0.54 + ABC 1.01 (installed on PATH). All routing here is deterministic (no LLM/network needed).

### 9.1 Unit + integration suite

`python3 -m unittest tests.test_alpha`

```
Ran 32 tests in 1.5s — OK
```

All 32 pass, including real Yosys/ABC optimization, exact positive and negative
internal-property checks, sequential transition-relation equivalence, backend fallback,
provider wiring, and transform round-trip validation.

### 9.2 Public testcases (40), end-to-end

`python3 tests/run_public_cases.py <all 40>` — each case is PASS iff every response is well-framed and no request fails or is unsupported, and the output netlist re-parses.

```
40 / 40 cases PASS
```

The independent answer oracle verified 105 analysis answers in tests01–20 with
**zero mismatches** (one response format was not machine-parsed by that oracle).
Transformation-heavy tests21–40 all completed with valid framing and parseable output
netlists. Exact written-netlist CEC passed on every audited design below the audit
tool's 30k-gate threshold; larger basis-expanded outputs passed the independent
simulation backstop. Complex case totals can exceed 60 s because each prompt is a
separate request; formal subprocesses remain timeout-bounded.

### 9.3 Functional-equivalence regression

The new oracle test (`test_transform_preserves_function_and_round_trips`) confirms a NAND/NOT basis conversion is functionally equivalent to the original and survives a write→parse round-trip with an identical gate set.

---

## 10. References

1. ICCAD 2026 Contest **Problem A** — *LLM-Assisted Netlist Exploration and Transformation*, C.-H. Chou, H.-C. Chiu, C.-J. Hsu, Y. Liu, Cadence Design Systems ([`A_20260212.pdf`](A_20260212.pdf)) and Q&A ([`A_QA_20260605.pdf`](A_QA_20260605.pdf)).
2. C. Wolf, *Yosys Open SYnthesis Suite* — https://yosyshq.net/yosys/
3. R. Brayton and A. Mishchenko, *ABC: A System for Sequential Synthesis and Verification*, CAV 2010.
4. *OpenROAD* — https://theopenroadproject.org/
5. T. Schick et al., *Toolformer: Language Models Can Teach Themselves to Use Tools*, arXiv:2302.04761, 2023.
6. S. Yao et al., *ReAct: Synergizing Reasoning and Acting in Language Models*, arXiv:2210.03629, 2022.

---

## 11. Demo Video

**Demo video:** https://youtu.be/QveliV2Po2k
Notice that team 5 is incorrectly implanted in the video, we are team 6.
---
