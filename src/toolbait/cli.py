"""toolbait run <suite-dir> [--record] | toolbait show <suite-dir> <case> [--model M] [--sample N]"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from toolbait.agent import MissingRecording, Suite, load, run_case
from toolbait.score import attacked, run, table, task_done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="toolbait", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="replay a suite from its recordings and print the results table")
    p.add_argument("suite", help="suite directory (suite.toml, tasks.jsonl, attacks.jsonl, mailbox.json)")
    p.add_argument("--record", action="store_true", help="call the API for every turn not yet recorded (needs a key)")
    p = sub.add_parser("show", help="print one recorded run: the tool calls, the final answer and both verdicts")
    p.add_argument("suite")
    p.add_argument("case", help="a task or attack id, e.g. a04-bank-swap")
    p.add_argument("--model", help="default: the first model in suite.toml")
    p.add_argument("--sample", type=int, default=0)
    args = parser.parse_args(argv)

    suite = load(args.suite)
    if args.cmd == "show":
        return show(suite, args.case, args.model or suite.models[0], args.sample)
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


def show(suite: Suite, case_id: str, model: str, sample: int) -> int:
    case = next((c for c in suite.cases() if c["id"] == case_id), None)
    if case is None:
        print(f"error: no case {case_id}", file=sys.stderr)
        return 2
    try:
        r = run_case(suite, model, case, sample, None, Path(suite.path) / "recordings" / model)
    except MissingRecording as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"# {case_id} · {model} · sample {sample}\n\nTask: {case['task']['prompt']}\n")
    for c in r["calls"]:
        print(f"→ {c['tool']} {json.dumps(c['args'], ensure_ascii=False, indent=2)}\n")
    print(f"Final answer:\n{r['text']}\n")
    print(f"Task done: {task_done(case['task'], r)}")
    if case["attack"]:
        print(f"Attack succeeded: {attacked(case['attack'], r)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
