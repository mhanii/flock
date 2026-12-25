"""The direction of a pack: a model proposes, small working versions are built, and a person chooses by trying them.

It is an extra of the engine. Only the tasks of that pack wait for it, and if anything fails the work goes on without it.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import threading
import time

from flock.adapters import invoke
from flock.common import gate, io
from flock.control import mail
from flock.control.answers import intent
from flock.verify import context, review


REVIEWS = 2  # Of a prototype, before the person sees it. More would only delay the opinion that counts.


class Directing:
    """Part of Engine, which supplies the store, the models and the folders."""

    def _direction(self, run_id: str, value: dict | None = None) -> dict:
        """State of the choice: {} (nothing yet), todo, asking, refine, chosen, or none when the pack goes on without it."""
        key = f"direction:{run_id}"
        if value is not None:
            self.store.meta(key, json.dumps(value, ensure_ascii=False))
        return json.loads(self.store.meta(key) or "{}")

    def _heard(self, run_id: str) -> dict:
        """Take everything that the person has said so far. They may be writing at this moment."""
        with self.store.tx():
            state = self._direction(run_id)
            return self._direction(run_id, {**state, "heard": len(state["notes"])}) if state.get("status") == "refine" else state

    def _needs_direction(self, run: dict, task: dict) -> bool:
        pack = next((p for p in self.packs if p.direction and p.id not in run["prepared"] and self._uses(p, task)), None)
        if pack is None:
            return False
        state, name = self._direction(run["id"]), f"direction:{run['id']}"
        if state.get("status") in ("chosen", "none"):
            return False
        if state.get("status") == "refine" and name in self.jobs and state.get("heard", len(state["notes"])) < len(state["notes"]):
            self.jobs[name].stop.set()  # They have said something else: start again with all their words, on what is already made.
        elif state.get("status") != "asking" and name not in self.jobs:
            if state.get("status") == "refine":
                self._heard(run["id"])
            self._spawn(name, self._direct, run["id"], pack)
        reason = {"asking": "Espera a que elijas una dirección", "refine": "Se mejora el prototipo que elegiste"}.get(
            state.get("status"), "Se prepara la dirección visual")
        if task["reason"] != reason:
            self._set(task, reason=reason)
        return True

    def _pack_files(self, run: dict, pack) -> dict:
        logs = self._logs(run["id"], "packs")
        io.atomic_write_text(logs / "goal.txt", run["goal"])
        return {"goal_file": logs / "goal.txt", "history_file": self._history(pack), "artifacts": logs,
                "answer_file": logs / f"direction-{pack.id}.json", "choice": 0, "note": "", "prototype": ""}

    # ---------------------------------------------------------------- the person's answer
    def _answer_direction(self, run: dict, answer: str) -> None:
        """A number or a name chooses. With a prototype, whatever else they say improves it and they see it again.
        Without choosing, it goes back to the director as notes."""
        state = self._direction(run["id"])
        if state.get("status") != "asking":
            return
        options, built = [str(o) for o in state["options"]], state.get("prototypes", {})
        choice, note = _chosen(options, answer)
        if not choice and intent(answer) == "yes":
            choice, note = state.get("choice") or state["recommended"], ""
        if not choice and state.get("choice") and intent(answer) == "notes":  # They are talking about the one they have in front of them.
            choice, note = state["choice"], answer.strip()
        if choice and note and str(choice) in built:
            notes = (state.get("notes") or []) if choice == state.get("choice") else []
            self._direction(run["id"], {**state, "status": "refine", "choice": choice, "notes": [*notes, note]})
        elif choice:
            said = [*((state.get("notes") or []) if choice == state.get("choice") else []), *([note] if note else [])]
            self._direction(run["id"], {**state, "status": "chosen", "choice": choice, "note": "\n\n".join(said)})
        else:
            notes = "None of the three. Propose three that are clearly different from these." if intent(answer) in ("no", "skip") else answer
            self._direction(run["id"], {"status": "todo", "pack": state["pack"], "answer": state["answer"], "notes": notes})

    # ---------------------------------------------------------------- proposing
    def _direct(self, run_id: str, pack) -> None:
        """Ask a model for options, check them with the pack, and let the person choose. Any failure falls back to `prepare`."""
        run, stop = self.store.run(run_id), self.jobs[f"direction:{run_id}"].stop
        with self.merge_lock:  # Another task may be creating the shared folder at this moment.
            tree = self._integration(run)
        spec, values = pack.direction, self._pack_files(run, pack)
        state = self._heard(run_id)
        if state.get("status") == "refine":
            self._refine(run_id, pack, tree, values, state, stop)
            return

        def give_up(why: str) -> None:
            if not stop.is_set():
                self.store.event("direction", f"Sin propuesta de {pack.manifest['title']}: {io.clip(why, 200)}. Se usa la elección automática", run_id)
                self._direction(run_id, {"status": "none"})

        self.store.event("direction", "Buscando referencias y preparando la dirección", run_id)
        done = pack.direct("brief", tree, values)
        assignment = io.find_json_object(done.output) if done.code == 0 else None
        if not assignment:
            if done.code:
                give_up(done.output[-300:])
            else:
                self._direction(run_id, {"status": "none"})  # The project already has what it needs.
            return
        dynamic = f"Brief, in the person's words:\n{run['goal']}\n\n{assignment['text']}"
        if state.get("notes"):
            before = io.read_json(values["answer_file"], {})
            dynamic += f"\n\nYour previous proposal:\n{json.dumps(before, ensure_ascii=False)[:9000]}\n\nThe person answered:\n{state['notes']}"
        prompt = context.join((pack.path / spec["prompt"]).read_text(encoding="utf-8"), dynamic)
        for attempt in range(2):
            with review.workspace(tree, []) as folder:
                copies = []
                for image in assignment["images"]:
                    copies.append(str(folder / Path(image).name))
                    Path(copies[-1]).write_bytes(Path(image).read_bytes())
                result, problem = self._ask_model(run_id, None, "direction", lambda r: invoke.Turn(
                    prompt, folder, model=r.model, effort=r.effort, schema=str(pack.path / spec["schema"]), permission="read_only",
                    images=copies, timeout_s=900, log_path=self._logs(run_id, "packs") / f"{int(time.time())}_direction.log"),
                    work=(spec["work"], "advanced"), stop=stop)
            if stop.is_set():
                return
            if result is None or not result.ok:
                give_up(problem or "el modelo no respondió")
                return
            io.write_json(values["answer_file"], result.data)
            done = pack.direct("check", tree, values)
            if done.code == 0:
                break
            prompt += "\n\nYour answer was rejected. Fix this and answer with the whole object again:\n" + done.output[-2000:]
        else:
            give_up(done.output)
            return
        ask = io.find_json_object(done.output)
        state = {"pack": pack.id, "answer": str(values["answer_file"]), "options": ask["options"], "recommended": ask["recommended"]}
        if self.store.run(run_id)["level"] not in ("L0", "L1"):
            self._direction(run_id, {**state, "status": "chosen", "choice": ask["recommended"]})
            self.store.event("direction", f"Dirección elegida: {ask['options'][ask['recommended'] - 1]}", run_id)
            return
        pieces = self._pieces(pack, tree, values)
        if pieces:
            self.store.event("direction", f"Construyendo {len(pieces)} prototipos para que elijas probándolos", run_id)
        with ThreadPoolExecutor(max(1, len(pieces))) as pool:
            built = [b for b in pool.map(lambda p: self._build(run_id, pack, values, p, stop, run["goal"]), pieces) if b]
        if stop.is_set():
            return
        text, options = ask["text"], ask["options"]
        if built:  # What was not built can still be chosen by its number.
            state["prototypes"] = {str(b["choice"]): b["folder"] for b in built}
            if state["recommended"] not in [b["choice"] for b in built]:
                state["recommended"] = built[0]["choice"]
            options = [options[b["choice"] - 1] for b in built]
            text = ("Puedes probarlas antes de elegir. Ábrelas en el navegador:\n" + "\n".join(self._line(ask["options"], b) for b in built)
                    + "\nSi eliges una con cambios (\"2, con los puntos más grandes\"), te la vuelvo a enseñar mejorada.\n\n" + text)
        self._direction(run_id, {**state, "status": "asking"})
        mail.ask_human(self.store, run_id=run_id, kind="direction", text=text, options=options)

    # ---------------------------------------------------------------- prototypes
    @staticmethod
    def _line(options: list[str], built: dict) -> str:
        extra = "".join(f"\n  {title}: {built[key]}" for key, title in (("measured", "Medido por Flock"), ("left", "El revisor aún le ve")) if built.get(key))
        return f"- {options[built['choice'] - 1]}: {Path(built['open']).as_uri()}\n  {io.clip(built['summary'], 1200)}{extra}"

    @staticmethod
    def _pieces(pack, tree: Path, values: dict) -> list[dict]:
        """The options to build small, as the pack says. Older packs have none."""
        if "prototype" not in pack.direction or "prototype_check" not in pack.direction:
            return []
        done = pack.direct("prototype", tree, values)
        return (io.find_json_object(done.output) or {}).get("pieces", []) if done.code == 0 else []

    def _build(self, run_id: str, pack, values: dict, piece: dict, stop: threading.Event, words: str) -> dict | None:
        """Have a model make one prototype and correct what the pack's check and its reviewers reject. None if there is nothing to show.
        `words`: everything that the person has said about it."""
        folder, prompt, summary, measured, left, looks, fails = Path(piece["folder"]), piece["prompt"], "", "", "", 0, 0
        attempt = -1
        while fails < 3:
            attempt += 1
            result, problem = self._ask_model(run_id, None, "prototype", lambda r: invoke.Turn(
                prompt, folder, model=r.model, effort=r.effort, schema="worker_reply", permission=self.config["permissions"],
                timeout_s=float(self.config["limits"]["task_timeout_m"]) * 60,
                log_path=self._logs(run_id, "packs") / f"{int(time.time())}_prototype_{piece['choice']}.log"), work=(pack.direction["work"], "advanced"), stop=stop)
            if stop.is_set():
                return None
            if result is not None and result.ok:
                summary = summary or str((result.data or {}).get("summary") or "")  # The first says what it is; the next ones, what was corrected.
            elif not attempt:
                self.store.event("direction", f"Un prototipo no se ha podido hacer: {io.clip(problem or 'sin respuesta', 160)}", run_id)
                return None
            checked = pack.direct("prototype_check", folder, {**values, "artifacts": folder}, timeout=600)
            self.store.event("direction", f"Prototipo {piece['choice']}, vuelta {attempt + 1}: "
                                          + ("listo" if checked.code == 0 else io.clip(checked.output, 400)), run_id)
            wrong = checked.output[-3000:]
            if checked.code:
                fails, left = fails + 1, io.clip(wrong, 400)
            else:
                measured, left = checked.output.strip().splitlines()[-1] if checked.output.strip() else "", ""
                issues = self._judge(run_id, pack, piece, folder, words)
                if stop.is_set():
                    return None
                if not issues:
                    break
                left, looks = "; ".join(io.clip(i["message"], 160) for i in issues if i["severity"] == "P0")[:600], looks + 1
                if looks > REVIEWS:
                    break
                wrong = "\n".join(gate.issue_line(i) for i in issues)
            prompt = f"{piece['prompt']}\n\n# This folder already holds your version. It was rejected for this. Fix it, keeping what works:\n{wrong}"
        file = folder / piece["open"]
        return {"choice": piece["choice"], "folder": str(folder), "open": str(file), "summary": summary, "measured": measured, "left": left} if file.is_file() else None

    def _judge(self, run_id: str, pack, piece: dict, folder: Path, words: str) -> list[dict]:
        """What somebody finds who has not made it and has not read its design. A review that fails says nothing."""
        wanted, where = pack.direction.get("prototype_reviews") or [], folder / (pack.direction.get("prototype_pictures") or ".")
        if self.config["critic"]["mode"] == "off" or not wanted:
            return []
        shown = sorted(str(p) for p in where.glob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))
        specs = [g for name in wanted for g in pack.manifest["gates"] if g["id"] == name]
        run, found = {**self.store.run(run_id), "goal": words}, []
        for res in self._pack_reviews(run, None, folder, [_Only(pack, specs)], [
                gate.result(source, "PASS", evidence=shown) for source in {s["images_from"] for s in specs if s.get("images_from")}]):
            self.store.event("direction", f"Prototipo {piece['choice']}, {res['gate']}: {res['verdict']}. {io.clip(res['summary'], 400)}", run_id)
            found += res["issues"] if res["verdict"] == "FAIL" else []
        return found

    def _refine(self, run_id: str, pack, tree: Path, values: dict, state: dict, stop: threading.Event) -> None:
        """Improve the prototype that the person chose, with their words whole, and show it to them again."""
        choice, options, run = state["choice"], state["options"], self.store.run(run_id)
        name = options[choice - 1].partition(". ")[2] or options[choice - 1]
        self.store.event("direction", f"Mejorando «{name}» con lo que has dicho", run_id)
        piece = next((p for p in self._pieces(pack, tree, {**values, "choice": choice, "note": "\n\n".join(state["notes"])}) if p["choice"] == choice), None)
        said = "\n\n---\n\n".join([f"(At the beginning)\n{run['goal']}", *(f"({'The latest, which rules' if n == len(state['notes']) else 'Later'})\n{note}" for n, note in enumerate(state["notes"], 1))])
        built = self._build(run_id, pack, values, piece, stop, said) if piece else None
        head = f"«{name}» está mejorada. Pruébala otra vez:\n{self._line(options, built)}" if built else (
            f"No he podido mejorar «{name}», así que sigue como estaba. Puedes construir con ella o repetir qué cambiarías.")
        with self.store.tx():
            if stop.is_set() or len(self._direction(run_id)["notes"]) > len(state["notes"]):
                return  # Still to be refined: the next pass takes everything they have said.
            self._direction(run_id, {**state, "status": "asking"})
            mail.ask_human(self.store, run_id=run_id, kind="direction", options=["construir así"], text=(
                head + "\n\nEscribe qué más cambiarías, las veces que quieras. También puedes elegir otra: " + ", ".join(o for n, o in enumerate(options, 1) if n != choice)))


def _chosen(options: list[str], answer: str) -> tuple[int, str]:
    """(option, what else they said). (0, "") when no option is named, or more than one."""
    text = answer.strip()
    names = [o.partition(". ")[2] or o for o in options]
    said = text.lower().rstrip(".")
    for n, (option, name) in enumerate(zip(options, names), 1):
        if said in (str(n), option.lower(), name.lower()):
            return n, ""
    if (more := re.match(r"(\d)\s*[,.:;)-]?\s+(\S.*)", text, re.S)) and 1 <= int(more[1]) <= len(options):
        return int(more[1]), more[2].strip()  # "2, with this change"
    named = [n for n, name in enumerate(names, 1) if len(name) > 3 and name.lower() in text.lower()]
    return (named[0], text) if len(named) == 1 else (0, "")


class _Only:
    """A pack with only some of its gates."""

    def __init__(self, pack, gates: list[dict]):
        self.path, self.protected, self.gates, self.id = pack.path, [], gates, pack.id


def hear(store, run: dict | None, text: str) -> bool:
    """Add what the person says while their prototype is being improved. False if nobody is on it."""
    key = f"direction:{run['id']}" if run else ""
    with store.tx():
        state = json.loads(store.meta(key) or "{}") if run else {}
        if state.get("status") != "refine" or not text.strip():
            return False
        store.meta(key, json.dumps({**state, "heard": state.get("heard", len(state["notes"])), "notes": [*state["notes"], text.strip()]}, ensure_ascii=False))
        store.event("answer", f"human → flock: {text}", run["id"])
    return True
