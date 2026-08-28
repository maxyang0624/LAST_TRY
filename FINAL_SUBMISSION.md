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

These build on the audited LLM planning and ABC/BENCH proof engine merged from PR #1.
