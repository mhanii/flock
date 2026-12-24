#!/usr/bin/env python3
"""GitHub Issues -> local mailboxes. Read, triage, fan out. Never writes to GitHub.

  router.py                         poll every 45 s
  router.py --once [--mock FILE]    one pass, optionally on {"issues": [...], "comments": [...]}
"""
import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

import state
import usage

ROUTED = ("request", "answer", "decision", "handoff")
ALERT_LABELS = {"blocker", "conflict", "security"}
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
CONTRACT = "CONTRACT.md"
USAGE_EVERY = 300  # seconds
UNDELIVERED = 180  # seconds a message may wait for an agent that is not running
HEADER_RE = re.compile(r"(to|from|type|artifact|verify|urgent)\s*:\s*(.+)$", re.I)
PULL_RE = re.compile(r"/pull/\d+(?:#|$)")


def gh(*args):
    p = subprocess.run(["gh", *args], capture_output=True, text=True, cwd=str(state.ROOT), timeout=60)
    if p.returncode != 0:
        raise RuntimeError(f"gh {args[0]}: {p.stderr.strip()[:200]}")
    return p.stdout.strip()


def fetch(path):
    out = gh("api", "--paginate", "repos/{owner}/{repo}/" + path, "--jq", ".[] | @json")
    return [json.loads(line) for line in out.split("\n") if line]  # splitlines() also cuts at U+2028


def parse(body):
    """Split a message into its `key: value` header and its text."""
    fields, lines = {}, (body or "").strip().splitlines()
    while lines:
        m = HEADER_RE.match(lines[0].strip())
        if not m:
            break
        fields[m.group(1).lower()] = m.group(2).strip()
        lines.pop(0)
    return fields, " ".join(" ".join(lines).split())


def clip(text, size, number):
    return text if not text or len(text) <= size else f"{text[:size]}… CUT, read it all: gh issue view {number} --comments"


def to_message(item, login):
    """Reduce a GitHub issue or comment to the few fields triage needs."""
    fields, text = parse(item.get("body"))
    author = item["user"]["login"]
    labels = {l["name"].lower() for l in item.get("labels", [])}
    sender, _, device = fields.get("from", author).partition("@")
    kind = fields.get("type", "").lower()
    if not kind:  # written by a person in the GitHub UI
        mentioned = re.search(rf"(?<![\w/])@{re.escape(login)}\b", item.get("body") or "", re.I)
        kind = next((k for k in ROUTED if k in labels), "request" if mentioned else "fyi")
    if item.get("author_association") not in TRUSTED:
        kind = "fyi"
    elif labels & ALERT_LABELS or kind in ALERT_LABELS or CONTRACT.lower() in fields.get("artifact", "").lower():
        kind = "blocker"
    elif kind not in ROUTED:
        kind = "fyi"
    number = item.get("number") or int(item["issue_url"].rsplit("/", 1)[-1])
    urgent = kind in ROUTED and (fields.get("urgent", "").lower() in ("1", "true", "yes") or "urgent" in labels)
    return {
        "id": item["node_id"], "type": kind, "issue": number, "from": sender, "device": device or author,
        "to": fields.get("to", "@orchestrators"), "what": clip(text or item.get("title", ""), 300, number),
        "artifact": clip(fields.get("artifact"), 200, number), "verify": clip(fields.get("verify"), 300, number),
        "urgent": urgent,
        "url": item["html_url"], "at": item["created_at"] if isinstance(item.get("created_at"), str) else "",
    }


def route(msg, device, urgent_steers=None):
    """Handle one message. Returns False if its recipient is not running yet."""
    if msg["type"] == "blocker":
        state.update_status(event=msg, alert=dict(msg, acknowledged=False))
        state.notify(f"RED ALERT from {msg['from']}@{msg['device']}: {msg['what']}")
    elif msg["type"] != "fyi" and msg["device"].lower() != device.lower():
        to = state.recipients(msg["to"])
        what = msg["what"]
        if not to:
            if time.time() - msg.setdefault("waiting_since", time.time()) < UNDELIVERED:
                return False
            to, what = state.recipients("@orchestrators"), f"(for {msg['to']}, who is not running here) {what}"
        if not to:
            return False
        urgent = bool(msg.get("urgent"))
        state.deliver(to, f"{msg['type']} #{msg['issue']} from {msg['from']}@{msg['device']}",
                      what, msg["artifact"], msg["verify"], urgent=urgent)
        if urgent and urgent_steers is not None:
            urgent_steers.append((state.steer_targets(to), f"{msg['from']}@{msg['device']}", what))
        state.update_status(event=dict(msg, delivered_to=to))
    else:
        state.update_status(event=msg)
    return True


def poll(login, device, mock=None):
    path = state.INBOX / "router.json"
    saved = state.read_json(path, {"since": "", "seen": [], "waiting": []})
    first = not path.exists()
    since_val = saved.get("since") or ""
    if since_val <= "1970-01-01T00:00:00Z":  # GitHub REST API returns [] for epoch-zero since=1970-01-01T00:00:00Z
        since_val = ""
    if mock:
        issues, comments = mock["issues"], mock["comments"]
    else:
        q = f"&since={since_val}" if since_val else ""
        issues = fetch(f"issues?state=all&per_page=100{q}")
        comments = fetch(f"issues/comments?per_page=100{q}")
    # Continue from GitHub's clock, not ours. A comment also updates its issue, and issues are read first,
    # so their newest time is safe for both. Two minutes of overlap; `seen` removes repeats.
    since = since_val
    closed, newest = set(), ""
    for i in issues:
        if not isinstance(i, dict):
            continue
        if i.get("state") == "closed" and isinstance(i.get("number"), int):
            closed.add(i["number"])
        # Bad cursor metadata must not prevent delivery (especially of a blocker).
        updated = i.get("updated_at")
        if isinstance(updated, str) and updated > newest:
            with contextlib.suppress(ValueError, OverflowError):
                overlap = datetime.strptime(updated, "%Y-%m-%dT%H:%M:%SZ") - timedelta(minutes=2)
                since = max(since, overlap.strftime("%Y-%m-%dT%H:%M:%SZ"))
                newest = updated
    seen = set(saved["seen"])
    batch = {}
    for i in issues + comments:
        url = i.get("html_url") if isinstance(i, dict) else None
        if not isinstance(i, dict) or "pull_request" in i or (isinstance(url, str) and PULL_RE.search(url)):
            continue
        try:
            if i["node_id"] + "!" in seen:
                continue
            msg = to_message(i, login)
        except Exception as e:  # one malformed item must not stop all the others
            print(f"skipped {i.get('html_url')}: {e!r}", file=sys.stderr, flush=True)
            continue
        if msg["type"] == "blocker":
            msg["id"] += "!"  # an issue already read can still become a blocker, once
        elif msg["id"] in seen:
            continue
        # Pages can overlap. Keep one copy per node, preferring a blocker in either order.
        if msg["type"] == "blocker" or i["node_id"] not in batch:
            batch[i["node_id"]] = msg
    new = list(batch.values())
    if first:  # joining late: threads that are already closed are history, not work
        new = [dict(m, type="fyi") if m["issue"] in closed else m for m in new]
    if any((m["artifact"] or "").startswith("origin/") and m["device"].lower() != device.lower() for m in new) and not mock:
        with contextlib.suppress(subprocess.TimeoutExpired):  # the other laptop pushed it before posting
            subprocess.run(["git", "-C", str(state.ROOT), "fetch", "-q", "origin"], timeout=60)
    urgent_steers = []
    with state.locked():
        # Another poll may have committed while we were fetching. Merge against its actual
        # queue and cursor, and never replay a delivery or undo a later blocker.
        saved = state.read_json(path, saved)
        prev_since = saved.get("since") or ""
        since = max(since, "" if prev_since <= "1970-01-01T00:00:00Z" else prev_since)
        seen = set(saved["seen"])
        new = [m for m in new if m["id"] not in seen and m["id"] + "!" not in seen]
        # A late blocker label also supersedes any still-queued copy of this request.
        blocked = {m["id"][:-1] for m in new if m["type"] == "blocker"}
        pending = [m for m in saved["waiting"] if m["id"] not in blocked]
        waiting = [m for m in pending + sorted(new, key=lambda m: m["at"]) if not route(m, device, urgent_steers)]
        saved = {"since": since, "seen": (saved["seen"] + [m["id"] for m in new])[-5000:], "waiting": waiting}
        state.write_json(path, saved)
        state.update_status(router={"device": device, "last_poll": state.now(), "error": None,
                                    "undelivered": waiting})
    for args in urgent_steers:
        state.steer_urgent(*args)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--once", action="store_true")
    p.add_argument("--mock")
    p.add_argument("--interval", type=int, default=45)
    a = p.parse_args()
    mock = None
    if a.mock:
        with open(a.mock, encoding="utf-8") as f:
            mock = json.load(f)
    login, usage_at, usage_thread = None, 0, None
    while True:
        if not a.once and time.time() - usage_at > USAGE_EVERY and not (usage_thread and usage_thread.is_alive()):
            usage_at = time.time()
            usage_thread = threading.Thread(target=usage.collect, daemon=True)
            usage_thread.start()
        try:
            login = login or ("mock" if mock else gh("api", "user", "--jq", ".login"))
            device = os.environ.get("TEAM_DEVICE") or state.run("git", "-C", str(state.ROOT), "config", "--get", "teamwork.device") or login
            poll(login, device, mock)
            print(f"{state.now()} polled", flush=True)
        except Exception as e:  # a network blip must not kill the router
            print(f"{state.now()} error: {e}", file=sys.stderr, flush=True)
            if a.once:
                return 1
            with state.locked():
                old = state.read_json(state.STATUS, {}).get("router", {})
                state.update_status(router=dict(old, error=str(e)))
        try:
            state.fire_due_timers()  # Backstop for a detached sleeper that died before its deadline.
        except Exception as e:
            print(f"{state.now()} timer error: {e}", file=sys.stderr, flush=True)
        with state.locked():
            state.warn_stalled()
        if a.once:
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
