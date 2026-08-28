# ICCAD 2026 Problem A — Final Submission (team `cada1056` / SOCV Team 6)

The submitted artifact is [`cada1056_final.tar.gz`](cada1056_final.tar.gz): the exact
self-contained package uploaded to the TSRI evaluation host (**RedHat 8, glibc 2.28**).
It extracts flat and runs with no installation:

```sh
mkdir -p final_test_submission
tar xzf cada1056_final.tar.gz -C final_test_submission
cd final_test_submission
./cada1056_final -config <config_file_path>
```

It bundles everything the host lacks: a relocatable **CPython 3.11.15** (the host has only
Python 2 and 3.6), and **Yosys 0.66 + ABC 1.01** with their own dynamic loader and
libraries. Bundling third-party binaries is permitted per contest Q&A A15. See
`SUBMISSION_README.md` **inside the tarball** for the host self-checks.

The third-party binaries live only inside the tarball, not in git history — the repository
stays source-only plus the archived artifacts.

## What changed since the alpha submission

The alpha scoresheet ([`cada1056_alpha.xlsx`](cada1056_alpha.xlsx)) scored 399.02 across
40 cases with **5 testcases marked INCOMPLETE** and the optimization column at **8.02**.
Both were traced to specific defects, and both are fixed here.

1. **Every request is answered.** A hard per-request wall-clock guard (50 s for basic
   operations, 280 s otherwise) plus a top-level exception guard mean a slow or failing
   request can no longer end a testcase and forfeit every question after it. A request cut
   short has its half-applied edit rolled back, so later answers are never computed from
   an unverified design. (Five of the release cases run an equivalence check on the same
   112k-gate netlist, which is what made this the most expensive failure mode.)
2. **Cost-function optimization actually optimizes.** A request naming a gate basis *and*
   asking for an optimization ("minimize the critical path depth, keeping the netlist
   NAND/NOT only") was matching the basis-rewrite rule, making it a no-op that scored
   zero. It is now routed as an optimization with a constraint; the search maps directly
   into the required basis with ABC, ranks candidates by the cost the prompt names, and
   commits the cheapest one that verifies.
3. **Cones rooted on a register output are no longer empty.** "The cone of output n11[0]"
   where that net is a DFF Q now covers the logic feeding the register; registers met
   deeper in remain traversal boundaries, per the Q&A rule that DFF.Q behaves as a
   primary input.
4. **Formal checks are bounded by the request budget** instead of running unbounded, with
   the simulation-verified result standing when a proof cannot finish in time.
5. **The model decides a plan disagreement, not the regex router.** The beta submission
   executed the deterministic reference whenever it differed from the LLM's plan, which
   makes the router authoritative on every prompt it happens to recognize. The final round
   contains hidden prompts (Q&A A6.2), so the router is back to being a reference and a
   fallback; it still wins for session setup and file I/O, where it is exact and a
   hallucinated case name or path would void the whole testcase.
6. **Three routing bugs that answered a different question than the one asked.** The
   English "and"/"or" in ordinary prose was read as a gate type -- "List all NAND gates in
   this design with their input and output signals" resolved to AND and returned nothing;
   31 prompts in the 0813 release resolved to the wrong primitive. "With constant inputs
   (0 or 1)" applied no filter at all and listed every gate of that type. And reconnect_pin
   took the word "to" as its target signal.
7. **Answers are written for the judge.** Scoring is LLM-as-a-judge on semantic
   equivalence (Q&A A14.4), so a response like "Last transformation removed NAND count: 0"
   is now "0 NAND gates were removed/eliminated by the constant propagation operation".
8. **Atomic netlist writes**, and a write is never cut short by the basic-operation budget:
   every later question in the case is graded against that file.

These build on the audited LLM planning and ABC/BENCH proof engine merged from PR #1.

9. **Routing is budgeted by the request's clock.** A basic operation has 60 s in total
   and the work can take most of it, so a rate-limited endpoint gets 20 s to route it
   rather than 45 s. Measured on the largest release design with a stalled endpoint, the
   output write goes from 81.5 s (over the limit) to 56.7 s (inside it); requests on the
   300 s clock keep the full routing budget.

## Verification

`python3 -m unittest tests.test_alpha` — 43 tests, all pass.

The packaged artifact was run against all 91 testcases of the 0813 release: **680 requests,
every one answered, no failed or unsupported request**. Slowest single request 75 s against
limits of 60 s (basic) and 300 s (other). Depth-optimization cases, where the alpha scored
8.02 of a possible 40-ish:

| case | depth before → after | | case | depth before → after |
|---|---|---|---|---|
| test22 | 41 → 25 | | test39 | 134 → 103 |
| test23 | 33 → 19 | | test44 | 383 → 270 |
| test24 | 25 → 21 | | test49 | 43 → 26 |
| test27 | 54 → 29 | | test63 | 26 → 19 |
| test31 | 58 → 41 | | test90 | 2 → 2 (already optimal) |

test35 goes 35 → 37: its prompt requires the cone of n2281 to hold only AND/OR/NOT gates,
and satisfying that hard requirement costs two levels that no candidate recovers. The
constraint outranks the cost function.
