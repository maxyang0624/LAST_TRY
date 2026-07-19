# ICCAD 2026 Problem A — Alpha Test Submission (team `cada1056` / SOCV Team 6)

This repository archives the **alpha-test** submission for ICCAD 2026 Contest Problem A.

## The submitted artifact
[`cada1056_alpha.tar.gz`](cada1056_alpha.tar.gz) is the exact self-contained package
uploaded to the TSRI evaluation host (**RedHat 8, glibc 2.28**). It extracts flat and
runs with no installation:

```sh
tar xzf cada1056_alpha.tar.gz
./cada1056_alpha -config <config_file_path>
```

It bundles everything the host lacks:
- a relocatable **CPython 3.11.15** (the host has only Python 2 & 3.6),
- **Yosys 0.66 + ABC 1.01** (from the OSS CAD Suite) with their own dynamic loader and
  libraries, so they ignore the host's older glibc (the host has no Yosys),
- our pure standard-library source under [`src/`](src/).

Bundling third-party binaries is permitted per contest Q&A A15. See
`SUBMISSION_README.md` **inside the tarball** for full details and the host self-checks.

## Source
The application source is in [`src/`](src/) (Verilog parser, gate-level EDA engine,
LLM agent/router, session orchestration). The project report is in
[`README.md`](README.md).

The third-party binaries (Python, Yosys/ABC) live **only inside the tarball**, not in
git history — the repository stays source-only plus the one archived artifact.
