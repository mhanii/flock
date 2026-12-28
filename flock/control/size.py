"""How big a request is. A small change needs no plan, no director and no jury: one agent, and somebody who checks it.

Flock decides and says so; the person can always decide otherwise. In doubt, or if nobody could answer, it is not small.
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import threading
import time

from flock.adapters import invoke
from flock.common import config as cfg, io, paths, schema
from flock.verify import context, review

SIZES = ("small", "full")
ROUNDS = 1        # Corrections of a small change after it is looked at: two passes in all.
GREW_FILES = 3    # A small change that ends up in more files than twice the expected ones, and than this, was not small.
GREW_LINES = 400

RUBRIC = """You decide how much process a request deserves. You do not do the work. Do not run commands and do not open files.

"small" only if all of this is true:
- it changes something that already exists, and you could say which part;
- whether it is done can be seen by looking at the result, or with one test;
- count the separate things it asks for: at most three, and each one is simple: move, resize, reword, recolour one element, remove, fix a fault that is described;
- it does not change how the project is organised, what data is stored, who can do what, money, passwords or anything that cannot be undone.
"full" for everything else: something new, a new look for the whole, several parts that depend on each other, a request to explore or to propose,
or a fault whose cause nobody knows. A short sentence can ask for a lot, and a long one for very little: judge the work, not the text.
If you hesitate between the two, answer "full".

- title: what is asked, in the person's language, in at most 10 words.
- why: one short sentence for the person, in their language, without technical words.
- kind: what the work is mostly about.
- touches: the files of the list that would probably change. Empty if you cannot tell.
- ignore: only when the person says, in any of their messages, that they do not care about something of this list or that it must be ignored.
  Copy the identifier exactly. Never deduce it: not mentioning something is not ignoring it. If a later message takes it back, leave it out."""


def read(store, run_id: str) -> dict:
    return json.loads(store.meta(f"size:{run_id}") or "{}")


def write(store, run_id: str, **changes) -> dict:
    with store.tx():
        now = {**read(store, run_id), **changes}
        store.meta(f"size:{run_id}", json.dumps(now, ensure_ascii=False))
    return now


def is_small(store, run_id: str) -> bool:
    return read(store, run_id).get("size") == "small"


def ignored(store, run_id: str) -> frozenset[str]:
    return frozenset(read(store, run_id).get("ignore") or ())


def grew(expected: list[str], changed: list[str], lines: int) -> bool:
    return lines > GREW_LINES or len(changed) > max(GREW_FILES, 2 * len(expected))


class Sizing:
    """Part of Engine, which supplies the store and the models."""

    def _measure(self, run_id: str, request: str, about: str, stop: threading.Event | None = None, before: list[str] = ()) -> dict:
        """Decide the size of `request` and what the person wants ignored. `about`: what there is now. `before`: their earlier messages.
        What the person decided about the size is respected. `measured` says whether a model answered."""
        optional = {rule: text for pack in self.packs for rule, text in (pack.manifest.get("optional_rules") or {}).items()}
        dynamic = "\n\n".join(filter(None, [
            "What can be ignored:\n" + ("\n".join(f"- {rule}: {text}" for rule, text in optional.items()) or "(nothing)"),
            f"What there is now:\n{about}",
            "\n\n".join(["Earlier messages of the person, only to know what they want ignored:", *before]) if before else "",
            f"Kinds of work: {', '.join(context.kind_names(kinds))}" if (kinds := cfg.kinds(self.config)) != cfg.DEFAULTS["kinds"] else "",
            f"The request:\n{request}"]))
        form = schema.adapted("size", paths.state_dir(self.root) / "schemas", list(cfg.kinds(self.config)))
        with review.workspace(self.root, []) as folder:
            result, problem = self._ask_model(run_id, None, "size", lambda r: invoke.Turn(
                context.join(RUBRIC, dynamic), folder, model=r.model, effort=r.effort, schema=form, permission="read_only", timeout_s=240,
                log_path=self._logs(run_id, "size") / f"{int(time.time())}.log"), work=("general", "normal"), stop=stop)
        said = result.data if result is not None and result.ok and result.data else {}
        with self.store.tx():  # They may have decided while the model was thinking.
            mine = read(self.store, run_id)
            size, by = (mine["size"], "human") if mine.get("by") == "human" else (said.get("size", "full"), "flock")
            now = write(self.store, run_id, size=size, by=by, title=said.get("title") or io.clip(request, 70), why=said.get("why") or "",
                        kind=said.get("kind") or "general", touches=said.get("touches") or [], ignore=[r for r in said.get("ignore") or [] if r in optional])
        if not said and not (stop and stop.is_set()):
            self.store.event("size", f"No he podido medir el cambio ({io.clip(problem or 'sin respuesta', 120)}): va con el proceso completo", run_id)
        elif said and by == "human":
            pass  # They know: it is what they asked for.
        elif said:
            reason = f": {now['why']}" if now["why"] else ""
            if size == "small":
                self.store.event("size", f"Lo trato como cambio pequeño{reason} Si prefieres el proceso completo: flk size full", run_id)
            else:
                self.store.event("size", f"Va con el proceso completo{reason} Si es solo un retoque: flk size small", run_id)
        for rule in now["ignore"]:
            self.store.event("size", f"No se tendrá en cuenta, como has pedido: {optional[rule]}", run_id)
        return {**now, "measured": bool(said)}

    def _promote(self, run_id: str, why: str) -> None:
        """It was not so small. From here on it gets the whole process."""
        write(self.store, run_id, size="full")
        self.store.event("size", f"Este cambio no era pequeño ({why}): sigue con la revisión completa", run_id)


# ---------------------------------------------------------------- several tries at the same work
def worth_another(versions: list[dict], rounds: int) -> bool:
    """No when the corrections are used up, when the last one made things worse or when it changed nothing for who judges.
    Each version has `look`, `score` (lower is better) and `issues`."""
    last, before = versions[-1], versions[:-1]
    if last["look"] > rounds:
        return False
    return not before or (last["score"] <= min(v["score"] for v in before)
                          and [i["message"] for i in last["issues"]] != [i["message"] for i in before[-1]["issues"]])


def best(versions: list[dict]) -> dict:
    """The one with the fewest serious findings, the newest among equals."""
    return min(reversed(versions), key=lambda v: v["score"])


def score(issues: list[dict]) -> list[int]:
    return [sum(i["severity"] == s for i in issues) for s in ("P0", "P1")]


def changed_lines(before: Path, after: Path, aside: tuple[str, ...] = ()) -> int:
    """Lines that change between two versions of a folder. One that only moves to another file is not a change."""
    def lines(folder: Path) -> Counter:
        return Counter(line.strip() for name in io.tree(folder, aside) if (folder / name).stat().st_size < 3_000_000
                       for line in (folder / name).read_text(encoding="utf-8", errors="replace").splitlines() if line.strip())
    old, new = lines(before), lines(after)
    return max(sum((new - old).values()), sum((old - new).values()))
