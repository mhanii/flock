"""A fake agent CLI: a real process that streams Codex-style events and spends no tokens.

Without a script it plans two small tasks and writes a file per task. FLOCK_MOCK_SCRIPT points to a
JSON list of rules; the first one whose `match` is found in the prompt and still has uses left wins:
  {"match": "regex", "times": 1, "sleep": 0, "write": {"a.txt": "text"}, "delete": ["b"],
   "run": [["git", "stash"]], "reply": {...} | "text", "fail": "error text", "usage": [input, cached, output]}
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


def emit(**event) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def pick(prompt: str) -> dict | None:
    path = os.environ.get("FLOCK_MOCK_SCRIPT")
    if not path:
        return None
    for idx, rule in enumerate(json.loads(Path(path).read_text(encoding="utf-8"))):
        if not re.search(rule["match"], prompt, re.S):
            continue
        # One marker file per use: O_EXCL makes the count safe between parallel agents.
        for use in range(rule.get("times", 10_000)):
            try:
                os.close(os.open(f"{path}.{idx}.{use}", os.O_CREAT | os.O_EXCL))
                return rule
            except FileExistsError:
                continue
    return None


def default_reply(prompt: str, schema: str) -> tuple[dict, dict]:
    if "plan" in schema:
        def task(key, deps):
            return {"key": key, "title": f"Parte {key}", "what": f"Create {key}.txt", "acceptance": [f"{key}.txt exists"],
                    "scope": [f"{key}.txt"], "depends_on": deps, "kind": "general", "difficulty": "normal", "role": None, "packs": [], "preview": None,
                    "verify": [["python", "-c", f"open('{key}.txt').read()"]]}
        return {}, {"summary": "Dos partes de ejemplo", "interfaces": [], "tasks": [task("base", []), task("extra", ["base"])], "questions": []}
    if "size" in schema:
        return {}, {"size": "full", "title": "", "why": "", "kind": "general", "touches": [], "ignore": []}
    if "review" in schema:
        return {}, {"verdict": "PASS", "summary": "Sin problemas", "issues": []}
    if "lessons" in schema:
        return {}, {"rules": []}
    found = re.search(r"^Task: ([a-z0-9-]+)", prompt, re.M)
    key = found[1] if found else "resultado"
    return {f"{key}.txt": f"Contenido de {key}\n"}, {
        "status": "done", "summary": f"Creado {key}.txt", "question": None, "messages": [], "preview": None}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--model")
    p.add_argument("--schema", default="")
    p.add_argument("--resume")
    p.add_argument("--image", action="append", default=[])
    p.add_argument("--read-only", action="store_true")
    a = p.parse_args()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    prompt = sys.stdin.read()
    emit(type="thread.started", thread_id=a.resume or str(uuid.uuid4()))
    rule = pick(prompt)
    writes, reply = default_reply(prompt, Path(a.schema).name)
    if rule:
        writes, reply = rule.get("write", {}), rule.get("reply", reply)
    rule = rule or {}
    for path, text in writes.items():
        emit(type="item.started", item={"type": "command_execution", "command": f"write {path}"})
        if not a.read_only:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(text, encoding="utf-8")
    for path in rule.get("delete", []):
        Path(path).unlink(missing_ok=True)
    for argv in rule.get("run", []):  # What an agent does in its terminal, whether or not it goes well.
        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(rule.get("sleep", 0))
    if rule.get("fail"):
        emit(type="turn.failed", error={"message": rule["fail"]})
        return 1
    text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
    emit(type="item.completed", item={"type": "agent_message", "text": text})
    used = rule.get("usage", [1000, 600, 100])
    emit(type="turn.completed", usage={"input_tokens": used[0], "cached_input_tokens": used[1], "output_tokens": used[2]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
