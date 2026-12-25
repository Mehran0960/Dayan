#!/usr/bin/env python3
"""Read-only public Shorts profile inspection; never logs in or uploads."""
from __future__ import annotations

import argparse
import json

from dayan_engine.destinations.aparat_shorts import list_channel_shorts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", default="OfferChin", help="Public Aparat channel username")
    parser.add_argument("--count", type=int, default=20, choices=range(1, 51))
    args = parser.parse_args()

    result = list_channel_shorts(args.username, count=args.count)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
