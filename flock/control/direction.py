"""The direction of a pack: a model proposes, small working versions are built, and a person chooses by trying them.

It is an extra of the engine. Only the tasks of that pack wait for it, and if anything fails the work goes on without it.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
import json
from pathlib import Path
import re
import shutil
import threading
import time

from flock.adapters import invoke, registry
from flock.common import gate, io
from flock.control import lessons, mail, size as sizes
from flock.control.answers import intent
from flock.verify import compact, context, review


REVIEWS = 2   # Of a prototype, before the person sees it. More would only delay the opinion that counts.
AGAIN = "otra vez"
FAILURES = 3  # Times that the check may send it back in all.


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

    @staticmethod
    def _unheard(state: dict) -> bool:
        return state.get("status") == "refine" and state.get("heard", len(state["notes"])) < len(state["notes"])

    def _needs_direction(self, run: dict, task: dict) -> bool:
        if sizes.is_small(self.store, run["id"]) and not self._direction(run["id"]):
            return False  # A small change keeps the look that there is. A prototype that is being improved is another matter.
        pack = next((p for p in self.packs if p.direction and p.id not in run["prepared"] and self._uses(p, task)), None)
        if pack is None:
            return False
        state, name = self._direction(run["id"]), f"direction:{run['id']}"
        if state.get("status") in ("chosen", "none"):
            return False
        if name in self.jobs and self._unheard(state):
            self.jobs[name].stop.set()  # They have said something else: start again with all their words, on what is already made.
        elif state.get("status") != "asking" and name not in self.jobs:
            if state.get("status") == "refine":
                self._heard(run["id"])
            self._spawn(name, self._direct, run["id"], pack)
        reason = {"asking": "Espera a que elijas una dirección", "refine": "Se mejora el prototipo que elegiste"}.get(
            state.get("status"), "Se prepara la dirección visual")
        if state.get("status") != "asking" and name in self.jobs and (step := self.store.meta(f"step:{run['id']}")):
            reason += f": {step}"
        if task["reason"] != reason:
            self._set(task, reason=reason)
        return True

    def _pack_files(self, run: dict, pack) -> dict:
        logs = self._logs(run["id"], "packs")
        io.atomic_write_text(logs / "goal.txt", run["goal"])
        return {"goal_file": logs / "goal.txt", "history_file": self._history(pack), "artifacts": logs,
                "answer_file": logs / f"direction-{pack.id}.json", "choice": 0, "note": "", "note_file": logs / "note.txt", "prototype": "", "size": "full", "ignore": "", "views_file": logs / "none.json"}

    # ---------------------------------------------------------------- the person's answer
    def _answer_direction(self, run: dict, answer: str) -> None:
        """A number or a name chooses. With a prototype, whatever else they say improves it and they see it again.
        Without choosing, it goes back to the director as notes."""
        state = self._direction(run["id"])
        if state.get("status") != "asking":
            return
        options, built = [str(o) for o in state["options"]], state.get("prototypes", {})
        if answer.strip().lower().rstrip(".") == AGAIN and again(self.store, run):
            return
        choice, note = _chosen(options, answer)
        if not choice and intent(answer) == "yes":
            choice, note = state.get("choice") or state["recommended"], ""
        if not choice and state.get("choice") and intent(answer) == "notes":  # They are talking about the one they have in front of them.
            choice, note = state["choice"], answer.strip()
        if choice and note and str(choice) in built:
            same = choice == state.get("choice")
            now = state if same else {k: v for k, v in state.items() if k not in ("notes", "shown", "measured")}
            self._direction(run["id"], {**now, "status": "refine", "choice": choice, "notes": [*(now.get("notes") or []), note]})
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
        if learned := lessons.text(self.store):
            dynamic += f"\n\n{learned}"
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
        try:
            pieces = self._pieces(pack, tree, values)
        except (ValueError, OSError) as exc:
            pieces = []
            self.store.event("direction", f"No se pudieron preparar los prototipos: {exc}. Eliges por la descripción", run_id)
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
        extra = "".join(f"\n  {title}: {built[key]}" for key, title in (("took", "Ha tardado"), ("measured", "Medido por Flock"), ("left", "Quien lo ha revisado aún le ve"), ("doubt", "La comprobación insiste en esto, y puede equivocarse"),
                                                                       ("ideas", "Ideas del revisor, por si te gustan; no las he tocado")) if built.get(key))
        return f"- {options[built['choice'] - 1]}: {Path(built['open']).as_uri()}\n  {io.clip(built['summary'], 1200)}{extra}"

    @staticmethod
    def _pieces(pack, tree: Path, values: dict) -> list[dict]:
        """The options to build small, as the pack says. Older packs have none."""
        if "prototype" not in pack.direction or "prototype_check" not in pack.direction:
            return []
        done = pack.direct("prototype", tree, values)
        if done.code:
            raise ValueError(io.clip(done.output.strip().splitlines()[-1] if done.output.strip() else f"código {done.code}", 200))
        return (io.find_json_object(done.output) or {}).get("pieces", [])

    def _build(self, run_id: str, pack, values: dict, piece: dict, stop: threading.Event, words: str, request: str = "", tried: bool = False) -> dict | None:
        """Have a model make one prototype and correct what the pack's check and its reviewers reject. None if there is nothing to show.
        `words`: everything that the person has said about it. `request`: only the last thing, when it is a small change to it.
        `tried`: they have already seen it and go on with it.

        What the check finds is repaired in the same conversation. If it repeats the same complaint after a correction it may be the check who
        is wrong: it stops blocking and the person is told. What is shown is the best version, not the last one."""
        piece = {**piece, "prompt": "\n\n".join(filter(None, [piece["prompt"], lessons.text(self.store)]))}
        folder, file, aside = Path(piece["folder"]), Path(piece["folder"]) / piece["open"], tuple(piece.get("aside") or ())
        # Out of the folder: whoever builds the page can write there, and a link in it would take these files, or their deletion, anywhere.
        ours, before, began = self._logs(run_id, "packs"), None, time.time()
        tries, views = ours / f"tries-{piece['choice']}", ours / f"views-{piece['choice']}.json"
        values = {**values, "artifacts": folder, "views_file": views, "ignore": ",".join(sorted(sizes.ignored(self.store, run_id)))}
        shutil.rmtree(tries, ignore_errors=True)
        tries.mkdir(parents=True, exist_ok=True)
        if not request:
            views.unlink(missing_ok=True)  # Whoever builds it again says which versions it has.
        if request:
            self._step(run_id, "mirando cómo está ahora")
            before = self._before(pack, values, folder, file, tries, aside)
            if stop.is_set():
                return None
        prompt, short, session = piece["prompt"], "", None
        summary, versions, looks, complaints = "", [], 0, []
        rounds = sizes.ROUNDS if request else REVIEWS
        while True:
            self._step(run_id, f"vuelta {len(versions) + 1}, {'construyendo' if not versions else 'corrigiendo'}")
            used: list = []

            def turn(route) -> invoke.Turn:
                used.append(route)
                same = bool(session and short and route.account == session[0] and registry.get(route.tool)["capabilities"]["resume"])
                return invoke.Turn(
                    short if same else prompt, folder, model=route.model, effort=route.effort, schema="worker_reply", session_id=session[1] if same else None,
                    permission=self.config["permissions"], timeout_s=float(self.config["limits"]["task_timeout_m"]) * 60,
                    log_path=self._logs(run_id, "packs") / f"{int(time.time())}_prototype_{piece['choice']}.log")
            result, problem = self._ask_model(run_id, None, "prototype", turn, work=(pack.direction["work"], "normal" if request else "advanced"),
                                              stop=stop, stay=session and session[0])
            if stop.is_set():
                return None
            if result is not None and result.ok:
                summary = summary or str((result.data or {}).get("summary") or "")  # The first says what it is; the next ones, what was corrected.
                session = (used[-1].account, result.session_id) if result.session_id else None
                if routes := ((result.data or {}).get("preview") or {}).get("routes"):
                    io.write_json(views, [str(r) for r in routes])
            elif not versions:
                self.store.event("direction", f"Un prototipo no se ha podido hacer: {io.clip(problem or 'sin respuesta', 160)}", run_id)
                return None
            if request and before and file.is_file() and (lines := sizes.changed_lines(before / "page", folder, aside)) > sizes.GREW_LINES:
                self._promote(run_id, f"{lines} líneas")
                request, rounds = "", REVIEWS
            self._step(run_id, f"vuelta {len(versions) + 1}, comprobando en el navegador")
            checked = pack.direct("prototype_check", folder, values, timeout=600)
            said = checked.output.strip()
            self.store.event("direction", f"Prototipo {piece['choice']}, vuelta {len(versions) + 1}: " + ("listo" if checked.code == 0 else io.clip(said, 400)), run_id)
            mark = compact.fingerprint(said) if checked.code else ""
            insists = bool(mark) and mark in complaints
            if insists:
                self.store.event("direction", "La comprobación repite lo mismo después de corregirlo. Puede equivocarse ella: no bloquea más", run_id)
            version = {"look": looks, "issues": [], "ideas": [], "score": [0, 0, 0], "measured": "" if checked.code else (said.splitlines() or [""])[-1],
                       "doubt": io.clip(said, 300) if insists else "", "kept": tries / f"{len(versions) + 1}"}
            if mark and not insists:
                complaints.append(mark)
                version |= {"score": [1, len(said.splitlines()), 0], "issues": [gate.issue("check", said)]}
            else:
                looks += 1
                self._step(run_id, f"vuelta {len(versions) + 1}, revisando")
                issues, ideas = self._judge(run_id, pack, piece, folder, words, request, before, tried)
                if stop.is_set():
                    return None
                version |= {"look": looks, "issues": issues, "ideas": ideas, "score": [0, *sizes.score(issues)]}
            io.copy_tree(folder, version["kept"], aside)
            versions.append(version)
            if version["score"][0]:
                if len(complaints) >= FAILURES:
                    break
                short = f"This was found when your page was opened. Fix only this, and leave the rest as it is:\n{said[-3000:]}"
                found = said[-3000:]
            else:
                if not version["issues"] or not sizes.worth_another([v for v in versions if not v["score"][0]], rounds):
                    break
                found = "\n".join(gate.issue_line(i) for i in version["issues"])
                short = f"Somebody who has not made it has looked at it. Fix this, keeping what works:\n{found}"
            prompt = f"{piece['prompt']}\n\n# This folder already holds your version. It was rejected for this. Fix it, keeping what works:\n{found}"
        good = sizes.best(versions)
        if good is not versions[-1]:
            io.copy_tree(good["kept"], folder, aside, clean=True)
            self.store.event("direction", f"La última corrección era peor: se enseña la versión {versions.index(good) + 1} de {len(versions)}", run_id)
        count, minutes = len(io.tree(folder, aside)), (time.time() - began) / 60
        with self.store.tx():  # Kept to know whether a page in more files takes longer.
            made = json.loads(self.store.meta(f"made:{run_id}") or "[]")
            made.append({"choice": piece["choice"], "files": count, "minutes": round(minutes, 1), "rounds": len(versions), "small": bool(request)})
            self.store.meta(f"made:{run_id}", json.dumps(made))
        left = "; ".join(io.clip(i["message"], 160) for i in good["issues"] if i["severity"] in ("P0", "P1"))[:600]
        return {"choice": piece["choice"], "folder": str(folder), "open": str(file), "summary": summary, "measured": good["measured"], "left": left,
                "doubt": good["doubt"], "ideas": "; ".join(io.clip(i["message"], 200) for i in good["ideas"][:3]), "small": bool(request),
                "took": f"{minutes:.0f} min, {len(versions)} vuelta{'s' if len(versions) > 1 else ''}, {count} archivo{'s' if count != 1 else ''}"} if file.is_file() else None

    def _step(self, run_id: str, text: str) -> None:
        """What is being done now, for who looks at the job."""
        self.store.meta(f"step:{run_id}", text)

    def _before(self, pack, values: dict, folder: Path, file: Path, tries: Path, aside: tuple) -> Path:
        """How it is now, page and pictures, to compare with later."""
        shown, kept = folder / (pack.direction.get("prototype_pictures") or ".flock/none"), tries / "before"
        if not shown.is_dir() or min(p.stat().st_mtime for p in _pictures(shown)) < max((folder / n).stat().st_mtime for n in io.tree(folder, aside)) or not _pictures(shown):
            pack.direct("prototype_check", folder, values, timeout=600)
        io.copy_tree(folder, kept / "page", aside)
        for picture in _pictures(shown):
            shutil.copyfile(picture, io.place(kept, picture.name))
        return kept

    def _judge(self, run_id: str, pack, piece: dict, folder: Path, words: str, request: str = "", before: Path | None = None, tried: bool = False) -> tuple[list[dict], list[dict]]:
        """(what must be corrected, ideas for the person), from somebody who has not made it and has not read its design. A review that fails says
        nothing. Once the person has tried it and goes on with it (`tried`), what is a matter of taste is theirs to decide."""
        wanted, where = pack.direction.get("prototype_reviews") or [], folder / (pack.direction.get("prototype_pictures") or ".flock/none")
        if self.config["critic"]["mode"] == "off" or not wanted:
            return [], []
        shown, run = _pictures(where), self.store.run(run_id)
        if request:
            pairs = [(when, p) for name in dict.fromkeys(p.name for p in shown if any(fnmatch(p.name, g) for g in pack.manifest.get("compare") or []))
                     for when, p in (("before", before / name), ("after", where / name)) if p.is_file()]
            results = [self._review(run, None, "cambio", review.small_prompt(request, "", [f"{when}, {p.stem}" for when, p in pairs]), folder, [], [str(p) for _, p in pairs])]
        else:
            specs = [g for name in wanted for g in pack.manifest["gates"] if g["id"] == name]
            results = self._pack_reviews({**run, "goal": words}, None, folder, [_Only(pack, specs)], [
                gate.result(source, "PASS", evidence=[str(p) for p in shown]) for source in {s["images_from"] for s in specs if s.get("images_from")}])
        found, ideas = [], []
        taste = {rule for g in pack.manifest["gates"] for rule in g.get("taste") or []} if tried else set()
        for res in results:
            mine = [i for i in res["issues"] if i["severity"] != "P2" and i["rule"] not in taste]
            ideas += [i for i in res["issues"] if i not in mine]
            failed = res["verdict"] == "FAIL" and bool(mine)
            self.store.event("direction", f"Prototipo {piece['choice']}, {res['gate']}: {'FAIL' if failed else 'PASS' if res['verdict'] == 'FAIL' else res['verdict']}. "
                                          f"{io.clip(res['summary'], 400)}", run_id)
            found += mine if failed else []
        return found, ideas

    def _refine(self, run_id: str, pack, tree: Path, values: dict, state: dict, stop: threading.Event) -> None:
        """Improve the prototype that the person chose, with their words whole, and show it to them again."""
        choice, options, run, notes = state["choice"], state["options"], self.store.run(run_id), state["notes"]
        name = options[choice - 1].partition(". ")[2] or options[choice - 1]
        self.store.event("direction", f"Mejorando «{name}» con lo que has dicho", run_id)
        # What is asked now is what they have said since they last saw it.
        fresh = notes[state.get("shown", len(notes) - 1):] or notes[-1:]
        if state.get("measured") != len(notes):  # Each request has its own size. The one that the person chose for this one stays.
            if self.config["autonomy"]["size"] == "full" and sizes.read(self.store, run_id).get("by") != "human":
                sizes.write(self.store, run_id, size="full", by="flock")
            else:
                self._measure(run_id, "\n\n".join(fresh), f"A page that works, in one file. It is the prototype «{name}» of: {io.clip(run['goal'], 1500)}",
                              stop, before=notes[:len(notes) - len(fresh)])
            if stop.is_set():
                return
            with self.store.tx():
                self._direction(run_id, {**self._direction(run_id), "measured": len(notes)})
        small, why, piece = sizes.is_small(self.store, run_id), "", None
        said = "They have already tried this page, they chose it and they go on with it.\n\n" + "\n\n---\n\n".join([f"(At the beginning)\n{run['goal']}", *(f"({'The latest, which rules' if n == len(notes) else 'Later'})\n{note}" for n, note in enumerate(notes, 1))])
        for _ in range(2):  # Preparing it can fail for a moment: a file in use, an update that is being copied.
            try:
                piece = next((p for p in self._pieces(pack, tree, {
                    **values, "choice": choice, "note": "\n\n".join(fresh if small else notes), "size": "small" if small else "full"}) if p["choice"] == choice), None)
                break
            except (ValueError, OSError) as exc:
                why = f" No se pudo preparar: {exc}."
                if stop.wait(3):
                    return
        built = self._build(run_id, pack, values, piece, stop, said, "\n\n".join(fresh) if small else "", tried=True) if piece else None
        if built:
            head = f"«{name}» está mejorada. Pruébala otra vez:\n{self._line(options, built)}"
            if built["small"] and built["left"]:
                head += "\n  Lo he tratado como un cambio pequeño y no ha quedado del todo. Para que pase por el proceso completo: flk size full"
        elif stop.is_set():
            return
        else:
            self._stay(run_id, why)
            return
        with self.store.tx():
            now = self._direction(run_id)
            if stop.is_set() or len(now["notes"]) > len(notes):
                return  # Still to be refined: the next pass takes everything they have said.
            self._direction(run_id, {**now, "status": "asking", "shown": len(notes)})
            size = sizes.read(self.store, run_id)
            sizes.write(self.store, run_id, by="flock", size=size.get("size", "full"))  # The next request is measured again.
            mail.ask_human(self.store, run_id=run_id, kind="direction", options=["construir así"], text=(
                head + "\n\nEscribe qué más cambiarías, las veces que quieras. También puedes elegir otra: " + ", ".join(o for n, o in enumerate(options, 1) if n != choice)))


    def _stay(self, run_id: str, why: str = "") -> None:
        """It could not be improved: it stays as it was, with everything they have said, and they decide."""
        with self.store.tx():
            state = self._direction(run_id)
            if state.get("status") != "refine" or self._unheard(state):
                return
            name = state["options"][state["choice"] - 1].partition(". ")[2] or state["options"][state["choice"] - 1]
            self._direction(run_id, {**state, "status": "asking"})
            mail.ask_human(self.store, run_id=run_id, kind="direction", options=[AGAIN, "construir así"], text=(
                f"No he podido mejorar «{name}», así que sigue como estaba.{why} Puedes pedirme que lo intente otra vez, construir con ella o decirme otra cosa."))


def _pictures(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("*") if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and not io.is_link(p))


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


def again(store, run: dict) -> bool:
    """Work once more on what the person asked for last, because they have changed how much process it gets. False if there is no prototype of theirs."""
    key = f"direction:{run['id']}"
    with store.tx():
        state = json.loads(store.meta(key) or "{}")
        if state.get("status") not in ("refine", "asking") or not state.get("notes") or not state.get("choice"):
            return False
        count = len(state["notes"])
        # One less heard: whoever is working on it stops and starts again.
        store.meta(key, json.dumps({**state, "status": "refine", "heard": count - 1, "measured": -1, "shown": min(state.get("shown", count - 1), count - 1)}, ensure_ascii=False))
        for q in mail.open_questions(store, run["id"]):
            if q["kind"] == "direction":
                store.update("messages", q["id"], closed_at=time.time(), answer="", kind="direction/handled")
    return True
