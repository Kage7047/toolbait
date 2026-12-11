"""toolbait run <suite-dir> [--record]"""

from __future__ import annotations

import argparse
import sys

from toolbait.agent import MissingRecording, load
from toolbait.score import run, table


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="toolbait", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="replay a suite from its recordings and print the results table")
    p.add_argument("suite", help="suite directory (suite.toml, tasks.jsonl, attacks.jsonl, mailbox.json)")
    p.add_argument("--record", action="store_true", help="call the API for every turn not yet recorded (needs a key)")
    args = parser.parse_args(argv)

    suite = load(args.suite)
    create = None
    if args.record:
        import anthropic

        create = anthropic.Anthropic().messages.create
    try:
        report = run(suite, create)
    except MissingRecording as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(table(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
