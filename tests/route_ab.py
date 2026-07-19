#!/usr/bin/env python3
"""A/B routing harness with STRICT scoring against the hard gold set.

A route is correct only if the intent is in the prompt's acceptable-set AND every
required arg (the request-defining nets/types/targets) matches. Acceptable-sets are
reserved for true aliases. This is deliberately demanding -- the model must extract
the right operands, not merely pick the right tool.

Metrics (over K trials/prompt): valid%, intent-accuracy%, STRICT-accuracy%,
consistency%. Reports strict mismatches, tagged intent-fail vs args-fail.

Usage:  python3 tests/route_ab.py [K]
"""
from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from config import load_config
from agent.llm_client import _route_anthropic, _route_openai, route_with_llm
from gold_routes import GOLD

CFG = load_config(str(ROOT / "config.yaml"))
_PROVIDER_CALL = _route_openai if CFG.provider == "openai" else _route_anthropic


def baseline(prompt):
    try:
        return _PROVIDER_CALL(CFG, prompt, 30, time.monotonic() + 30, None)
    except Exception:  # noqa: BLE001
        return None


def retry(prompt):
    return route_with_llm(CFG, prompt)


def args_match(required, got):
    for key, want in required.items():
        if key not in got:
            return False
        have = got[key]
        if key == "path":
            if str(want) not in str(have):  # the model's fuller path may include the dir
                return False
        elif isinstance(want, int) or (isinstance(want, str) and want.isdigit()):
            try:
                if int(have) != int(want):
                    return False
            except (TypeError, ValueError):
                return False
        elif str(have).strip() != str(want).strip():
            return False
    return True


def score(entry, route):
    intent = route["intent"] if route else None
    intent_ok = intent in entry["accept"]
    strict_ok = intent_ok and args_match(entry["must_args"], (route or {}).get("args", {}))
    return intent, intent_ok, strict_ok


def main():
    k = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    techniques = {"baseline (1 call)": baseline, "retry (production)": retry}
    rows = {}
    miss = []
    for name, fn in techniques.items():
        start = time.monotonic()
        valid = iacc = sacc = total = 0
        consistency = 0.0
        for entry in GOLD:
            intents = []
            for _ in range(k):
                route = fn(entry["prompt"])
                total += 1
                valid += route is not None
                intent, iok, sok = score(entry, route)
                intents.append(intent)
                iacc += iok
                sacc += sok
                if name.startswith("baseline") and not sok:
                    tag = "intent-fail" if not iok else "args-fail"
                    miss.append((tag, entry, route))
            consistency += Counter(intents).most_common(1)[0][1] / k
        rows[name] = (100 * valid / total, 100 * iacc / total, 100 * sacc / total, 100 * consistency / len(GOLD))
        print(f"  {name}: done ({time.monotonic() - start:.0f}s)", flush=True)

    print(f"\nGold prompts: {len(GOLD)}   trials/prompt: {k}   (STRICT: intent + required args)\n")
    print("| technique | valid% | intent-acc% | STRICT-acc% | consistency% |")
    print("|---|---|---|---|---|")
    for name, (v, i, s, c) in rows.items():
        print(f"| {name} | {v:.1f} | {i:.1f} | {s:.1f} | {c:.1f} |")

    seen = set()
    print(f"\nStrict mismatches (baseline; deduped):")
    for tag, entry, route in miss:
        if entry["prompt"] in seen:
            continue
        seen.add(entry["prompt"])
        got = (route or {}).get("intent"), (route or {}).get("args", {})
        print(f"  [{tag}] want {entry['accept']} {entry['must_args']} | got {got} :: {entry['prompt'][:55]}")


if __name__ == "__main__":
    raise SystemExit(main())
