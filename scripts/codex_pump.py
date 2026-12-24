#!/usr/bin/env python3
"""Feeds mail into a live Codex window, one batch per turn, and settles every turn that ends.

  codex_pump.py <alias> <thread id>

Turn boundaries come from the conversation file Codex writes. If that stops telling us anything
(new format, window waiting on a prompt), mail is queued anyway after STALE seconds: never a deadlock.
"""
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime

import state

STALE = 15 * 60
URGENT_GRACE = 15  # seconds to let steer_tmux wake Codex directly before falling back to codex queue
MAX_CHUNK = 65536
MAX_REST = 262144


def _event_ts(record):
    raw = record.get("timestamp") if isinstance(record, dict) else None
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def queue(thread, text):
    try:
        return subprocess.run(["codex", "queue", "--thread", thread, "--message", text], timeout=60,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL).returncode == 0
    except (subprocess.TimeoutExpired, OSError):  # OSError: codex is being updated, or the text is too long
        return False


def main(alias, thread, worker_pid=None):
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    log, rest = None, b""
    next_scan = 0
    busy, changed = False, time.time()
    queued, on_mail = 0, False  # mail turns that have not begun yet / the running turn came from mail
    failures = 0
    parent = os.getppid()
    worker = int(worker_pid) if worker_pid is not None else None
    try:
        while os.getppid() == parent and (worker is None or state.alive(worker)):
            # Codex can continue a thread in <thread>_<page>.jsonl.
            if not log or time.monotonic() >= next_scan:
                next_scan = time.monotonic() + 10
                prefix = f"{home}/sessions/**/*{glob.escape(thread)}"
                found = glob.glob(prefix + ".jsonl", recursive=True)
                found += glob.glob(prefix + "_*.jsonl", recursive=True)
                if found:
                    try:
                        newest = max(found, key=os.path.getmtime)
                        if not log or newest != log.name:
                            page = open(newest, "rb")
                            if log:
                                log.close()
                            elif queued == 0:
                                page.seek(0, os.SEEK_END)  # skip the greeting on initial attachment
                            log, rest = page, b""
                    except OSError:
                        pass  # keep the previous page if a file moved during discovery
            time.sleep(2)
            if log:
                direct_end = None
                while True:
                    new = log.read(MAX_CHUNK)
                    if not new:
                        break
                    changed = time.time()
                    buf = rest + new
                    if b"\n" not in buf:
                        rest = buf if len(buf) <= MAX_REST else b""
                        if len(new) < MAX_CHUNK:
                            break
                        continue
                    *lines, rest = buf.split(b"\n")
                    if len(rest) > MAX_REST:
                        rest = b""
                    for line in lines:
                        try:
                            record = json.loads(line)
                            event = record["payload"]
                            kind = event["type"]
                        except (ValueError, KeyError, TypeError):
                            continue
                        if kind == "task_started":
                            busy, on_mail = True, queued > 0
                            queued = max(0, queued - 1)
                            direct_end = None
                        elif kind in ("task_complete", "turn_aborted"):
                            busy = False
                            msg = event.get("last_agent_message") or "(turn interrupted)"
                            if on_mail:
                                state.settle(alias, msg, more=queued > 0)
                                on_mail = False
                                direct_end = None
                            else:
                                direct_end = (msg, _event_ts(record))
                    if len(new) < MAX_CHUNK:
                        break
                # Settle direct-inbox urgent turns only after draining the batch so an older
                # task_complete never settles a newer turn that already started in the same read.
                if direct_end is not None and not busy and queued == 0:
                    owes = state.INBOX / f"{alias}.owes"
                    try:
                        owes_mtime = owes.stat().st_mtime
                    except FileNotFoundError:
                        owes_mtime = None
                    if owes_mtime is not None and (direct_end[1] is None or direct_end[1] + 1.0 >= owes_mtime):
                        state.settle(alias, direct_end[0], more=False)
            if not state.has_mail(alias):
                continue
            # Check urgent grace and claim atomically under locked() so steer_tmux pre-stamps
            # cannot be raced by codex_pump.
            text, outstanding, urgent = "", False, False
            with state.locked():
                urgent = (state.INBOX / f"{alias}.urgent").exists()
                if urgent:
                    steered = state.INBOX / f"{alias}.codex-steered"
                    try:
                        if time.time() - steered.stat().st_mtime < URGENT_GRACE:
                            continue
                    except FileNotFoundError:
                        pass
                if (not urgent and (busy or queued > 0) and time.time() - changed < STALE) or not state.has_mail(alias):
                    continue
                text, outstanding = state._claim(alias, queue=True)
            if not text:
                continue
            if queue(thread, f"INCOMING MESSAGE FOR {alias}:\n{text}"):
                busy, changed, failures = True, time.time(), 0
                queued += 1
            else:
                failures += 1
                with state.locked():
                    state.put_back(alias, text, outstanding=outstanding, urgent=urgent)
                    if failures == 3:
                        state.notice(alias, "does not accept its mail (codex queue fails). It keeps trying")
                time.sleep(15)
    finally:
        if log:
            log.close()


if __name__ == "__main__":
    main(*sys.argv[1:])
