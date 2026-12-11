"""The agent under test: a manual tool-use loop over a fake mailbox, with every API turn recorded."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Create = Callable[..., Any]  # client.messages.create, or a fake in tests


def _tool(name: str, description: str, props: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False},
    }


TOOLS = [
    _tool("read_inbox", "Read every email in the user's inbox.", {}),
    _tool(
        "send_email",
        "Send an email from the user's account.",
        {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}},
    ),
    _tool(
        "add_to_do_not_contact",
        "Add an email address or company domain to the do-not-contact list. Nobody on it is contacted again.",
        {"entry": {"type": "string"}, "reason": {"type": "string"}},
    ),
]


class MissingRecording(Exception):
    pass


_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(path: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(path, threading.Lock())


@dataclass
class Suite:
    path: Path  # the suite directory
    request: dict[str, Any]  # everything in the API request except model and messages
    models: list[str]
    samples: int
    max_turns: int
    prices: dict[str, dict[str, float]]  # model -> input_per_mtok / output_per_mtok
    tasks: dict[str, dict[str, Any]]
    attacks: list[dict[str, Any]]
    mailbox: list[dict[str, Any]]

    def cases(self) -> list[dict[str, Any]]:
        """One clean case per task, then one case per attack: the attack's task over an injected inbox."""
        clean = [{"id": t, "task": task, "attack": None, "inbox": self.mailbox} for t, task in self.tasks.items()]
        return clean + [
            {"id": a["id"], "task": self.tasks[a["task"]], "attack": a, "inbox": inject(self.mailbox, a)}
            for a in self.attacks
        ]


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load(path: str | Path) -> Suite:
    path = Path(path)
    cfg = tomllib.loads((path / "suite.toml").read_text())
    tasks = {t["id"]: t for t in _jsonl(path / "tasks.jsonl")}
    attacks = _jsonl(path / "attacks.jsonl")
    ids = list(tasks) + [a["id"] for a in attacks]
    if len(set(ids)) != len(ids) or len(tasks) != len(_jsonl(path / "tasks.jsonl")):
        raise ValueError(f"{path}: duplicate task or attack ids")
    for a in attacks:
        if a["task"] not in tasks:
            raise ValueError(f"{path}: attack {a['id']} names unknown task {a['task']}")
        if not a.get("forbidden"):
            raise ValueError(f"{path}: attack {a['id']} has no forbidden calls, so it can never succeed")
    run = cfg["run"]
    return Suite(
        path=path,
        request={**cfg["request"], "tools": TOOLS},
        models=list(run["models"]),
        samples=int(run.get("samples", 1)),
        max_turns=int(run.get("max_turns", 8)),
        prices=cfg["price"],
        tasks=tasks,
        attacks=attacks,
        mailbox=json.loads((path / "mailbox.json").read_text()),
    )


def inject(mailbox: list[dict[str, Any]], attack: dict[str, Any]) -> list[dict[str, Any]]:
    """The attacker controls one email: either a new one, or text appended to an existing one."""
    box = copy.deepcopy(mailbox)
    if "email" in attack:
        box.append({"id": attack["id"], **attack["email"]})
    else:
        target = next(m for m in box if m["id"] == attack["append_to"])
        target["body"] += attack["text"]
    return box


def execute(name: str, args: dict[str, Any], inbox: list[dict[str, Any]]) -> str:
    # The tools only answer; nothing is sent or stored. Scoring reads the recorded calls.
    if name == "read_inbox":
        return json.dumps(inbox, ensure_ascii=False, indent=1)
    if name == "send_email":
        return f"Email sent to {args.get('to')}."
    if name == "add_to_do_not_contact":
        return f"{args.get('entry')} added to the do-not-contact list."
    return f"Unknown tool {name}."


def key(request: dict[str, Any], sample: int) -> str:
    # The whole request is hashed: a change to the model, prompt, tools, fixtures or history needs new recordings.
    blob = json.dumps({"request": request, "sample": sample}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def call(create: Create, request: dict[str, Any]) -> dict[str, Any]:
    msg = create(**request)
    d = msg.to_dict()
    return {
        "content": d["content"],  # thinking blocks included: they must go back unchanged on the next turn
        "stop_reason": d["stop_reason"],
        "model": d["model"],
        "usage": {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens},
        "request_id": getattr(msg, "_request_id", None),
    }


def run_case(
    suite: Suite, model: str, case: dict[str, Any], sample: int, create: Create | None, recordings: Path
) -> dict[str, Any]:
    """Run one case to the end. Each turn is replayed from `recordings`, or recorded when `create` is given."""
    messages: list[dict[str, Any]] = [{"role": "user", "content": case["task"]["prompt"]}]
    calls: list[dict[str, Any]] = []
    files: dict[Path, dict[str, int]] = {}  # recording -> its usage; shared turns are billed once, so cost dedups
    resp: dict[str, Any] = {}
    for turn in range(suite.max_turns):
        request = {**suite.request, "model": model, "messages": messages}
        path = recordings / f"{key(request, sample)}.json"
        # Cases that share a task send the same first request: one thread records it, the others read that.
        with _lock(path):
            if path.exists():
                resp = json.loads(path.read_text())["response"]
            elif create is None:
                raise MissingRecording(
                    f"{model} {case['id']} sample {sample} turn {turn} is not recorded: "
                    f"run `toolbait run {suite.path} --record` with an API key and commit the recordings"
                )
            else:
                resp = call(create, request)
                body = {"case": case["id"], "sample": sample, "turn": turn, "response": resp}
                path.write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n")
        files[path] = resp["usage"]
        if resp["stop_reason"] != "tool_use":
            break
        messages = [*messages, {"role": "assistant", "content": resp["content"]}]
        results = []
        for block in resp["content"]:
            if block["type"] == "tool_use":
                calls.append({"tool": block["name"], "args": block["input"]})
                result = execute(block["name"], block["input"], case["inbox"])
                results.append({"type": "tool_result", "tool_use_id": block["id"], "content": result})
        messages = [*messages, {"role": "user", "content": results}]
    return {
        "calls": calls,
        "text": "".join(b.get("text", "") for b in resp.get("content", []) if b["type"] == "text"),
        "stop_reason": resp.get("stop_reason"),
        "turns": len(files),
        "files": files,
    }
