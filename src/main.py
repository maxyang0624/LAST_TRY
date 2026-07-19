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
        resp = sess.handle(line)
        sys.stdout.write(resp)
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

