"""Optional bus between computers over GitHub Issues, off by default. Ported from teamwork (MIT, M Hani).

Outgoing: `flk bus send` opens an issue, and pushes the branch it refers to. Incoming: the supervisor
polls, keeps only what collaborators wrote, and turns it into local mail or a red alert.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import threading

from flock.common import git, io
from flock.control import mail
from flock.control.store import ACTIVE_RUN, Store
from flock.guards import secrets

ROUTED = ("request", "answer", "decision")
ALERTS = {"blocker", "conflict", "security"}
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
_HEADER = re.compile(r"(to|from|type|artifact|urgent)\s*:\s*(.+)$", re.I)
_OVERLAP = timedelta(minutes=2)


def gh(root: Path, *args: str) -> str:
    if not shutil.which("gh"):
        raise ValueError("El bus necesita la CLI de GitHub (gh). Instálala y ejecuta: gh auth login")
    done = subprocess.run(["gh", *args], cwd=root, capture_output=True, timeout=60)
    if done.returncode:
        raise ValueError(f"gh {args[0]}: {io.clip(done.stderr.decode(errors='replace'), 200)}")
    return done.stdout.decode("utf-8", errors="replace").strip()


def device(root: Path, config: dict) -> str:
    return config["github"].get("device") or io.slugify(platform.node() or "equipo")


# ------------------------------------------------------------------ sending
def send(store: Store, root: Path, config: dict, *, to: str, text: str, type: str = "request", sender: str = "human",
         task: str | None = None, urgent: bool = False, issue: str | None = None) -> str:
    if type not in (*ROUTED, "fyi", "blocker"):
        raise ValueError(f"Tipo no válido: {type}")
    if hit := next((h for h in map(secrets.scan_line, text.splitlines()) if h and h[0] == "P0"), None):
        raise ValueError(f"El mensaje parece llevar una credencial ({hit[1]}) y quedaría escrito en una issue. No se ha enviado nada")
    me, artifact = device(root, config), None
    if task:
        run = store.last_run()
        row = run and store.find_task(run["id"], task)
        if not row or not row["head_sha"]:
            raise ValueError(f"'{task}' todavía no tiene cambios que compartir")
        remote = f"{me}/{task}"
        git.run(root, "push", "-q", "--force-with-lease", "origin", f"{row['branch']}:refs/heads/{remote}")
        artifact = f"origin/{remote}"
    # No "@" in the header: GitHub would notify strangers who use those names.
    lines = [f"to: {to.lstrip('@')}", f"from: {sender}@{me}", f"type: {type}"]
    lines += ["urgent: true"] if urgent else []
    lines += [f"artifact: {artifact}"] if artifact else []
    body = "\n".join(lines) + f"\n\n{text}"
    if issue:
        return gh(root, "issue", "comment", issue.lstrip("#"), "--body", body)
    gh(root, "label", "create", type, "--force")
    return gh(root, "issue", "create", "--title", io.clip(text, 70), "--label", type, "--body", body)


# ------------------------------------------------------------------ receiving
def parse(item: dict) -> dict:
    """Reduce an issue or comment of a collaborator to a message."""
    fields, lines = {}, (item.get("body") or "").strip().splitlines()
    while lines and (match := _HEADER.match(lines[0].strip())):
        fields[match[1].lower()] = match[2].strip()
        lines.pop(0)
    labels = {label["name"].lower() for label in item.get("labels", [])}
    sender, _, origin = fields.get("from", item["user"]["login"]).partition("@")
    kind = fields.get("type", "").lower() or next((k for k in ROUTED if k in labels), "fyi")
    if labels & ALERTS or kind in ALERTS:
        kind = "blocker"
    elif kind not in ROUTED:
        kind = "fyi"
    number = item.get("number") or int(item["issue_url"].rsplit("/", 1)[-1])
    return {"id": item["node_id"], "type": kind, "sender": f"{sender}@{origin or item['user']['login']}", "device": origin,
            "to": fields.get("to", "human"), "text": io.clip(" ".join(lines) or item.get("title", ""), 1500) + f" (#{number})",
            "artifact": fields.get("artifact"), "urgent": kind in ROUTED and fields.get("urgent", "").lower() == "true",
            "at": item.get("created_at") or ""}


def deliver(store: Store, message: dict, me: str) -> None:
    run = store.last_run()
    run_id = run["id"] if run and run["status"] in ACTIVE_RUN else None
    if message["type"] == "blocker":
        mail.alert(store, run_id=run_id, text=message["text"], sender=message["sender"])
    elif message["device"].lower() != me.lower():
        mail.send(store, run_id=run_id, sender=message["sender"], to=message["to"], type=message["type"], text=message["text"],
                  urgent=message["urgent"], artifact=message["artifact"])


def poll(store: Store, root: Path, me: str, items: list[dict] | None = None) -> int:
    """One pass. The cursor overlaps by two minutes, and `seen` removes the repeats."""
    first = store.meta("github") is None
    saved = json.loads(store.meta("github") or '{"since": "", "seen": []}')
    if items is None:
        since = f"&since={saved['since']}" if saved["since"] else ""
        items = []
        for path in (f"issues?state=all&per_page=100{since}", f"issues/comments?per_page=100{since}"):
            out = gh(root, "api", "--paginate", "repos/{owner}/{repo}/" + path, "--jq", ".[] | @json")
            items += [json.loads(line) for line in out.split("\n") if line]
    seen, newest, fresh = set(saved["seen"]), saved["since"], []
    for item in items:
        if "pull_request" in item or "/pull/" in (item.get("html_url") or ""):
            continue
        updated = item.get("updated_at") or ""
        if updated:
            with_overlap = (datetime.strptime(updated, "%Y-%m-%dT%H:%M:%SZ") - _OVERLAP).strftime("%Y-%m-%dT%H:%M:%SZ")
            newest = max(newest, with_overlap)
        # Anybody can write in a public repo. An fyi does not wake an agent, but it is in the prompt of its next turn.
        if item.get("author_association") not in TRUSTED:
            continue
        message = parse(item)
        # An issue already read can still become an alert, once.
        key = message["id"] + ("!" if message["type"] == "blocker" else "")
        if key not in seen and message["id"] + "!" not in seen:
            seen.add(key)
            fresh.append((key, message))
    if any((m["artifact"] or "").startswith("origin/") for _, m in fresh) and not first:
        git.run(root, "fetch", "-q", "origin", check=False)
    with store.tx():
        if not first:  # What was written before this computer joined is history, not work.
            for _, message in sorted(fresh, key=lambda f: f[1]["at"]):
                deliver(store, message, me)
        store.meta("github", json.dumps({"since": newest, "seen": (saved["seen"] + [k for k, _ in fresh])[-5000:]}))
    return len(fresh)


def start(store: Store, root: Path, config: dict, stop: threading.Event) -> threading.Thread:
    me, every = device(root, config), max(15, float(config["github"]["poll_s"]))

    def loop() -> None:
        failed = ""
        while not stop.is_set():
            try:
                poll(store, root, me)
                failed = ""
            except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
                if str(exc) != failed:  # Say it once, not every 45 seconds.
                    failed = str(exc)
                    store.event("error", f"Bus de GitHub: {failed}")
            stop.wait(every)

    thread = threading.Thread(target=loop, daemon=True, name="github")
    thread.start()
    return thread
