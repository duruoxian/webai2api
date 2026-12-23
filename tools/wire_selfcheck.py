"""Run deterministic wire profile checks without contacting any upstream site."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Also support ``python tools/wire_selfcheck.py`` from the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from webai2api.adapters.wire import PROFILES, WireProfileMismatch, selfcheck


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", nargs="*", help="profile names; default: all six")
    args = parser.parse_args()
    names = args.profiles or list(PROFILES)
    for name in names:
        if name not in PROFILES:
            parser.error(f"unknown profile {name!r}; choose from {', '.join(PROFILES)}")
        try:
            selfcheck(PROFILES[name])
        except WireProfileMismatch as exc:
            print(f"wire.selfcheck {name}: FAIL ({exc})", file=sys.stderr)
            return 1
        print(f"wire.selfcheck {name}: OK")
    print(f"wire.selfcheck: {len(names)}/{len(names)} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
