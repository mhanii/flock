"""Messages between workers, the human and other machines.

Waiting costs nothing: nobody polls with a model. Mail stays here until the recipient's next turn,
and everything pending is delivered together in that one turn.
"""
from __future__ import annotations

import time

from flock.common import io
from flock.control.store import CLOSED, Store

# These start a turn in an idle worker. The rest wait for a turn that happens anyway.
MAX_TEXT = 30_000  # Far beyond any useful message: only a runaway agent gets there.
WAKES = ("request", "answer", "decision", "feedback")
HUMAN, PLANNER = "human", "planner"
_ALL, _HUMAN = ("all", "todos"), ("human", "parent", "main", "orchestrator", "humano")
RESERVED = {*_ALL, *_HUMAN, PLANNER}  # No task can have one of these names: its mail would go to somebody else.


def send(store: Store, *, run_id: str | None, sender: str, to: str, type: str, text: str, urgent: bool = False,
         artifact: str | None = None, task_id: str | None = None, kind: str = "", options: list[str] = (),
         reply_to: str | None = None, quiet: bool = False) -> list[str]:
    """Create one message per recipient. Returns their ids. Unknown recipients go to the human."""
    text = text.strip()
    if not text:
        raise ValueError("El mensaje está vacío")
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n(cortado: faltan {len(text) - MAX_TEXT} caracteres)"
    known = {t["key"] for t in store.tasks(run_id)} if run_id else set()
    names, wrong = [], []
    for name in (n.strip().lstrip("@").lower() for n in to.split(",")):
        if name in _ALL:
            names += [k for k in known if k != sender]
        elif name in _HUMAN or not name:
            names.append(HUMAN)
        elif name in known:
            names.append(name)
        else:
            wrong.append(name)
            names.append(HUMAN)
    ids = []
    lost = f"(para '{', '.join(wrong)}', que no existe en este trabajo) " if wrong else ""
    for name in dict.fromkeys(names):
        message_id, body = io.new_id("m-"), lost + text if name == HUMAN else text
        store.insert("messages", id=message_id, run_id=run_id, task_id=task_id, type=type, kind=kind, sender=sender,
                     recipient=name, text=body, artifact=artifact, urgent=int(urgent), options=list(options),
                     reply_to=reply_to, created_at=time.time())
        if not quiet:
            shown = body.split("\n", 1)[0] if type == "question" else body
            store.event(type, f"{sender} → {name}: {shown}", run_id, task_id)
        ids.append(message_id)
    return ids


def ask_human(store: Store, *, run_id: str, kind: str, text: str, options: list[str] = (), task_id: str | None = None,
              sender: str = "flock") -> str:
    """A question that pauses something until a person answers. kind tells the engine what to resume."""
    return send(store, run_id=run_id, sender=sender, to=HUMAN, type="question", text=text, kind=kind, options=options,
                task_id=task_id)[0]


def alert(store: Store, *, run_id: str | None, text: str, task_id: str | None = None, sender: str = "flock") -> str:
    """A blocker: only a human sees it, and no new worker starts until someone acknowledges it."""
    return send(store, run_id=run_id, sender=sender, to=HUMAN, type="blocker", text=text, task_id=task_id, kind="alert")[0]


def pending(store: Store, run_id: str, key: str, *, waking_only: bool = False) -> list[dict]:
    rows = store.all("SELECT * FROM messages WHERE run_id=? AND recipient=? AND delivered_at IS NULL "
                     "ORDER BY urgent DESC, created_at", run_id, key)
    return [m for m in rows if m["type"] in WAKES] if waking_only else rows


def delivered(store: Store, run_id: str, key: str) -> list[dict]:
    return store.all("SELECT * FROM messages WHERE run_id=? AND recipient=? AND delivered_at IS NOT NULL ORDER BY created_at", run_id, key)


def take(store: Store, run_id: str, key: str) -> list[dict]:
    """Empty a mailbox atomically."""
    with store.tx():
        rows = pending(store, run_id, key)
        now = time.time()
        for m in rows:
            store.update("messages", m["id"], delivered_at=now)
    return rows


def put_back(store: Store, rows: list[dict]) -> None:
    """The turn never reached the model: deliver this mail again next time."""
    for m in rows:
        store.update("messages", m["id"], delivered_at=None)


def render(rows: list[dict]) -> str:
    """The lines of a message go indented: one of them could look like another message, from somebody else."""
    return "\n".join(f"- {m['type']} from {m['sender']}{' (URGENT)' if m['urgent'] else ''}: " + "\n  ".join(m["text"].splitlines())
                     + (f" [{m['artifact']}]" if m["artifact"] else "") for m in rows)


def round_trips(store: Store, run_id: str, a: str, b: str) -> int:
    """How often two workers have gone back and forth. A decision settles the matter and resets the count."""
    rows = store.all("SELECT type FROM messages WHERE run_id=? AND ((sender=? AND recipient=?) OR (sender=? AND recipient=?)) "
                     "ORDER BY created_at", run_id, a, b, b, a)
    count = 0
    for m in rows:
        count = 0 if m["type"] == "decision" else count + (m["type"] == "answer")
    return count


def open_questions(store: Store, run_id: str | None = None) -> list[dict]:
    return store.all("SELECT * FROM messages WHERE recipient='human' AND type IN ('question','blocker') AND closed_at IS NULL "
                     "AND (? IS NULL OR run_id=? OR run_id IS NULL) ORDER BY created_at", run_id, run_id)


def alerts(store: Store) -> list[dict]:
    return store.all("SELECT * FROM messages WHERE type='blocker' AND closed_at IS NULL ORDER BY created_at")


def close(store: Store, message_id: str, answer: str) -> dict:
    """Answer a question or acknowledge an alert. The engine reads `answer` and resumes what was waiting."""
    if not answer.strip():  # Closed without an answer, nothing would ever resume it.
        raise ValueError("La respuesta está vacía")
    with store.tx():
        rows = store.all("SELECT * FROM messages WHERE id=? OR id=?", message_id, f"m-{message_id}")
        if not rows:
            raise ValueError(f"No existe el mensaje {message_id}")
        m = rows[0]
        if m["closed_at"]:
            raise ValueError(f"{m['id']} ya tiene respuesta")
        if m["type"] not in ("question", "blocker"):
            raise ValueError(f"{m['id']} no espera respuesta")
        store.update("messages", m["id"], answer=answer.strip(), closed_at=time.time(), delivered_at=time.time())
        store.event("answer", f"human → {m['sender']}: {answer}", m["run_id"], m["task_id"])
    return {**m, "answer": answer}


def cancel_questions(store: Store, run_id: str, task_id: str | None = None, *, alerts: bool = False) -> None:
    """With `alerts`, also those of a job that has ended: they must not stop the next one.
    A rule that was proposed is for other jobs: it goes on waiting for its answer whatever happens to this one."""
    store.execute("UPDATE messages SET closed_at=?, answer='' WHERE run_id=? AND (type='question' OR ? AND type='blocker') AND closed_at IS NULL "
                  "AND kind IS NOT 'lesson' AND (? IS NULL OR task_id=?)", time.time(), run_id, alerts, task_id, task_id)


def tell_human(store: Store, *, run_id: str | None, text: str, sender: str = "flock") -> None:
    """Something they should know and do not have to answer."""
    send(store, run_id=run_id, sender=sender, to=HUMAN, type="fyi", text=text)


# ------------------------------------------------------------------ timers
def add_timer(store: Store, *, run_id: str | None, to: str, text: str, delay_s: float, urgent: bool = False) -> str:
    timer_id = io.new_id("r-")
    store.insert("timers", id=timer_id, run_id=run_id, recipient=to.lstrip("@"), text=text, urgent=int(urgent),
                 due_at=time.time() + delay_s)
    return timer_id


def fire_due(store: Store) -> int:
    with store.tx():
        due = store.all("SELECT * FROM timers WHERE due_at<=?", time.time())
        for t in due:
            store.execute("DELETE FROM timers WHERE id=?", t["id"])
            to_task = t["run_id"] and store.find_task(t["run_id"], t["recipient"])
            if to_task and to_task["status"] in CLOSED and to_task["status"] != "done":
                continue
            send(store, run_id=t["run_id"], sender="timer", to=t["recipient"], type="feedback" if to_task else "fyi",
                 text=f"⏱ {t['text']}", urgent=bool(t["urgent"]))
    return len(due)
