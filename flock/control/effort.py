"""What each kind of job usually takes, from the ones this project has already finished. Said before a new one starts.

A job is like another when it began with the same size and the same kind of work. It keeps the size it began with even if it grew:
whoever starts a small change wants to know how long the ones that looked small took, and not only the ones that went well.
"""
from __future__ import annotations

import json
from statistics import median

from flock.common import io

ENOUGH = 5     # With fewer jobs alike there is nothing honest to say.
RECENT = 20    # Models and prices change: the old ones stop counting.
_WAY = {"small": "como cambio pequeño", "full": "con el proceso completo"}


def begin(store, run_id: str, size: str, kind: str) -> None:
    store.meta(f"effort:{run_id}", json.dumps({"size": size, "kind": kind}))


def mixed(store, run_id: str) -> None:
    """The size changed half way: what it takes says nothing about either. If it is planned again from the start, it `begin`s again."""
    if "minutes" not in _read(store, run_id):
        store.meta(f"effort:{run_id}", "{}")


def finish(store, run_id: str) -> None:
    """Write down what it took the first time it was ready. What the person asks for later is another request."""
    job = _read(store, run_id)
    if not job or "minutes" in job:
        return
    turns = store.one("SELECT COALESCE(SUM(input),0) input, COALESCE(SUM(cached),0) cached, COALESCE(SUM(output),0) output, "
                      "COALESCE(SUM(kind='worker' AND outcome='none'),0) worked FROM turns WHERE run_id=?", run_id)
    started = sum(bool(t["started_at"]) for t in store.tasks(run_id))
    store.meta(f"effort:{run_id}", json.dumps({
        **job, "minutes": round(_working(store, run_id) / 60, 2), "rounds": max(0, turns["worked"] - started),
        **{k: turns[k] for k in ("input", "cached", "output")}}))


def usual(store, size: str, kind: str) -> dict | None:
    """The middle one of the last jobs alike, or None if there are too few."""
    jobs = [json.loads(r["value"]) for r in store.all("SELECT value FROM meta WHERE key LIKE 'effort:%' ORDER BY rowid DESC")]
    alike = [j for j in jobs if "minutes" in j and (j["size"], j["kind"]) == (size, kind)][:RECENT]
    if len(alike) < ENOUGH:
        return None
    return {"jobs": len(alike), "minutes": median(j["minutes"] for j in alike), "rounds": round(median(j["rounds"] for j in alike)),
            "tokens": round(median(j["input"] + j["output"] for j in alike))}


def forecast(store, size: str, kind: str) -> str:
    """One line for the person, with the other size too if it is known: it helps them choose. "" when there is nothing to say."""
    said = []
    for way in (size, "full" if size == "small" else "small"):
        if u := usual(store, way, kind):
            rounds = "sin correcciones" if not u["rounds"] else "con una corrección" if u["rounds"] == 1 else f"con {u['rounds']} correcciones"
            said.append(f"{_minutes(u['minutes'])} {_WAY[way]}, {io.human_tokens(u['tokens'])} tokens y {rounds} ({u['jobs']} trabajos parecidos)")
    return f"Algo así suele tardar {'; '.join(said)}" if said else ""


def _read(store, run_id: str) -> dict:
    return json.loads(store.meta(f"effort:{run_id}") or "{}")


def _working(store, run_id: str) -> float:
    """Seconds in which some model or some check was at work. Waiting for the person, for a quota or in pause does not count."""
    spans = [(c["started_at"], c["ended_at"]) for c in store.all("SELECT started_at, ended_at FROM chats WHERE run_id=? AND ended_at IS NOT NULL", run_id)]
    spans += [(g["ts"] - (g["result"].get("duration_s") or 0), g["ts"]) for g in store.all("SELECT ts, result FROM gates WHERE run_id=?", run_id)]
    total, until = 0.0, 0.0
    for start, end in sorted(spans):
        total += max(0.0, end - max(start, until))
        until = max(until, end)
    return total


def _minutes(minutes: float) -> str:
    whole = round(minutes)
    if whole < 1:
        return "menos de un minuto"
    if whole < 60:
        return "un minuto" if whole == 1 else f"{whole} minutos"
    return io.human_duration(whole * 60)
