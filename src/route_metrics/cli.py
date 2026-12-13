from __future__ import annotations

import argparse
import json
import sys

from .gtfs import audit_feed
from .metrics import analyze_feed


def main() -> None:
    parser = argparse.ArgumentParser(prog="route-metrics")
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit", help="validate GTFS tables and references")
    audit.add_argument("--feed", required=True)
    audit.add_argument("--out", default="results")
    analyze = commands.add_parser("analyze", help="compute route and stop metrics")
    analyze.add_argument("--feed", required=True)
    analyze.add_argument("--districts")
    analyze.add_argument("--out", default="results")
    args = parser.parse_args()
    try:
        if args.command == "audit":
            result, _ = audit_feed(args.feed)
            import pathlib
            output = pathlib.Path(args.out)
            output.mkdir(parents=True, exist_ok=True)
            (output / "audit.json").write_text(
                json.dumps(result.as_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
            if result.errors:
                sys.exit(1)
        else:
            print(json.dumps(
                analyze_feed(args.feed, args.out, args.districts),
                ensure_ascii=False,
                indent=2,
            ))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()