#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys

from config import load_config
from session import SessionState


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-config", required=True)
    args = ap.parse_args()
    sess = SessionState(load_config(args.config))
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            resp = sess.handle(line)
        except Exception as exc:  # noqa: BLE001 - last resort; SessionState.handle
            # already contains its own guard, so reaching here means the failure
            # was in the framing itself. Emit a well-formed answer regardless:
            # an unframed or missing response would void the rest of the case.
            sess.response_id += 1
            resp = f"#RESPONSE {sess.response_id}\nRequest failed: {exc}\n#END {sess.response_id}\n"
        try:
            sys.stdout.write(resp)
            sys.stdout.flush()
        except BrokenPipeError:
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
