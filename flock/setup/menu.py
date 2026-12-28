"""flk config: a short tour the first time, then a menu to change one thing at a time.

Every answer is saved as soon as it is confirmed. Esc leaves a menu without changing anything.
"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import time
import unicodedata

from flock.adapters import registry
from flock.budget import probes
from flock.budget.quota import Quota
from flock.budget.routing import Router
from flock.common import config as cfg, git, io, paths, ui
from flock.setup import detect, pack_admin
from flock.verify import context, packs

LEVELS = [("L0  Manual", "apruebas el plan y cada entrega"), ("L1  Colaborativo", "apruebas el plan y la fusión (recomendado)"),
          ("L2  Supervisado", "solo te pregunta si algo se atasca, y al fusionar"),
          ("L3  Autónomo", "trabaja sin preguntar hasta la fusión")]
PERMISSIONS = [("auto", "cada CLI revisa las acciones de riesgo por su cuenta (recomendado)"),
               ("sandbox", "solo escribe en su carpeta; en Codex, además, sin red"),
               ("bypass", "sin límites: puede ejecutar cualquier comando con tu usuario")]
CRITIC = [("final", "una revisión de todo el trabajo al terminar (recomendado)"), ("task", "una por tarea: más calidad y más gasto"),
          ("off", "ninguna: solo las comprobaciones automáticas")]
QUOTA_MODES = [("auto", "Flock la pregunta a la CLI, sin gastar tokens"), ("manual", "la escribes tú y Flock descuenta lo que gasta"),
               ("hybrid", "automática, y la tuya si la consulta falla")]
SKILL_TARGETS = {"Claude Code": Path.home() / ".claude/skills", "Codex": Path.home() / ".codex/skills",
                 "Cursor": Path.home() / ".cursor/skills"}
KEEP_ORDER = "Flock sigue tu orden. Pasa al siguiente si no queda cuota, si la cuenta está ocupada o si algo falla."


# ------------------------------------------------------------------ words
def describe_windows(entry: dict) -> str:
    if entry["error"]:
        return entry["error"][:70]
    pools: dict[str, list[dict]] = {}
    for w in entry["windows"]:
        pools.setdefault(w["pool"], []).append(w)
    # The fullest limit first: it is the one that decides, and long lines get cut.
    parts = [("" if name == "default" else re.sub(r" models$", "", name, flags=re.I) + " ")
             + ", ".join(f"{w['window']} {w['used_pct']:.0f}%" for w in rows)
             for name, rows in sorted(pools.items(), key=lambda p: -max(w["used_pct"] for w in p[1]))]
    return "usado " + " · ".join(parts) if parts else "sin datos de cuota"


def _plain(text: str) -> str:
    return unicodedata.normalize("NFD", text.lower()).encode("ascii", "ignore").decode()


def kind_named(text: str, config: dict) -> str:
    """'datos', 'Documentación' or 'data' -> the name used in the file."""
    for kind, title in cfg.work(config).items():
        if _plain(text) in (kind, _plain(title)):
            return kind
    raise ValueError(f"No conozco el trabajo '{text}'. Hay: {', '.join(t.lower() for t in cfg.work(config).values())}")


def _chain(routes: list[str]) -> str:
    return " → ".join(routes)


def _levels(kind: str) -> tuple[str, ...]:
    return ("normal",) if kind in ("plan", "review") else cfg.DIFFICULTY


def _describe_work(kind: str, prefs: dict) -> str:
    normal, advanced = prefs.get("normal"), prefs.get("advanced")
    parts = [_chain(normal)] if normal else []
    if advanced:
        parts.append(f"avanzado: {_chain(advanced)}")
    if not parts:
        return "sin elegir: todas las cuentas" if kind == "general" else "lo decide Flock, mejor de otro proveedor" if kind == "review" else "como General"
    return " · ".join(parts) + (" · solo estos" if prefs.get("only") else "")


def work_table(config: dict) -> str:
    rows = []
    for kind, title in cfg.work(config).items():
        prefs = config["work"].get(kind, {})
        usual = "todas las cuentas" if kind == "general" else "mejor de otro proveedor" if kind == "review" else "como General"
        hard = "" if kind in ("plan", "review") else _chain(prefs.get("advanced", [])) or ui.paint("con más esfuerzo", "dim")
        then = "" if kind == "general" else "espera" if prefs.get("only") else "sigue con General"
        rows.append([title, _chain(prefs.get("normal", [])) or ui.paint(usual, "dim"), hard, then])
    return ui.table(rows, ["TRABAJO", "NORMAL", "AVANZADO", "SI NO PUEDEN"])


def _sections(config: dict) -> dict[str, tuple[str, str]]:
    active = [n for n, a in config["accounts"].items() if a.get("enabled", True)]
    special = [f"{cfg.kind_title(config, k)}: {_describe_work(k, v)}" for k, v in config["work"].items() if k != "general" and k in cfg.work(config) and (v.get("normal") or v.get("advanced"))]
    general = _describe_work("general", config["work"].get("general", {}))
    on = [f"{n} ({v})" for n, v in config["packs"].items() if v and v != "off"]
    return {
        "cuentas": ("Cuentas y cuotas", ", ".join(active) or "ninguna"),
        "preferencias": ("Quién hace qué", "; ".join([*special, f"General: {general}"])),
        "autonomia": ("Autonomía", " ".join(LEVELS[cfg.LEVELS.index(config["autonomy"]["level"])][0].split()) + ", "
                      + LEVELS[cfg.LEVELS.index(config["autonomy"]["level"])][1]),
        "packs": ("Packs", ", ".join(on) or "ninguno"),
        "avanzado": ("Avanzado", "permisos, límites, revisión, roles, otras aplicaciones"),
        "probar": ("Probar", "comprueba que todo responde")}


def summary(config: dict) -> str:
    return "\n".join(f"{title:<18}{text}" for name, (title, text) in _sections(config).items() if name not in ("avanzado", "probar"))


# ------------------------------------------------------------------ saving
def save_work(kind: str, level: str, routes: list[str] | None, only: bool | None = None) -> None:
    """None leaves the list as it is; an empty one goes back to the general order."""
    data = cfg.read(paths.user_config())
    prefs = data.setdefault("work", {}).setdefault(kind, {})
    if routes is not None:
        prefs.pop(level, None)
        if routes:
            prefs[level] = list(dict.fromkeys(routes))
    if only is not None:
        prefs.pop("only", None)
        if only:
            prefs["only"] = True
    if not any(prefs.get(k) for k in cfg.DIFFICULTY):
        del data["work"][kind]
    elif kind not in cfg.compose(data)["kinds"] and kind not in cfg.OWN_WORK and kind not in cfg.profile_kinds():
        data.setdefault("kinds", {})[kind] = False  # Only this project has it. In the others the name is known, and off.
    _write(data)


def _write(data: dict) -> None:
    problems = cfg.validate(cfg.compose(data))
    if problems:
        raise ValueError("\n".join(problems))
    cfg.save(paths.user_config(), data, cfg.HEADER)


def install_skill(target: Path) -> Path:
    """Teach another agent app to drive this team with the same commands."""
    destination = target / "flock"
    shutil.copytree(paths.DATA / "skills" / "flock", destination, dirs_exist_ok=True)
    return destination


def suggested(name: str, account: dict, models: list[str], stronger: bool = False) -> str:
    """The recommended route of an account, as it is written in the file."""
    model = detect.best_model(account["tool"], models)
    effort = ("high" if stronger else "medium") if registry.get(account["tool"]).get("efforts") else ""
    if stronger and not effort and (higher := model.replace("-medium", "-high")) in models:
        model = higher
    return name + (f"/{model}" if model else "") + (f"@{effort}" if effort else "")


def join_general(data: dict, name: str, models: dict[str, list[str]]) -> list[str]:
    """Add an account at the end of the general order. Returns the new order."""
    general = data.setdefault("work", {}).setdefault("general", {})
    if not general.get("normal"):  # Until now everyone took part; keep it that way.
        general["normal"] = [suggested(n, a, models.get(n, [])) for n, a in data["accounts"].items() if a.get("enabled", True) and n != name]
    if not any(r.partition("/")[0].partition("@")[0] == name for r in general["normal"]):
        general["normal"].append(suggested(name, data["accounts"][name], models.get(name, [])))
    return general["normal"]


def _worth_using(account: dict, entry: dict) -> bool:
    """Marked by default: it answers, and its adapter has been tested for real."""
    return not entry["error"] and account.get("enabled", not registry.get(account["tool"]).get("experimental"))


def snapshot(accounts: dict, max_age_s: float = 0, only: list[str] | None = None) -> dict[str, dict]:
    quota = Quota(cfg.merge(cfg.DEFAULTS, {"accounts": accounts}))
    try:
        # Accounts that are off still show their state here.
        every = {n: {**a, "enabled": True} for n, a in accounts.items()}
        quota.config = {**quota.config, "accounts": every}
        probes.refresh(quota, max_age_s=max_age_s, only=only)
        return {e["account"]: e for e in quota.snapshot()}
    finally:
        quota.close()


def _here(data: dict) -> dict[str, str]:
    """The kinds of work of the project of this folder, or those of the person."""
    try:
        return cfg.work(cfg.load(git.toplevel(Path.cwd())))
    except (ValueError, OSError):
        return cfg.work(cfg.compose(data))


class Menu:
    def __init__(self):
        self.data = cfg.read(paths.user_config())
        self.data.setdefault("accounts", {})
        self.titles = _here(self.data)
        self.status: dict[str, dict] = {}

    # -------------------------------------------------------------- shared
    @property
    def config(self) -> dict:
        return cfg.compose(self.data)

    def active(self) -> list[str]:
        return [n for n, a in self.data["accounts"].items() if a.get("enabled", True)]

    def save(self) -> None:
        _write(self.data)

    def probe(self, *, max_age_s: float = 0, extra: dict | None = None, only: list[str] | None = None) -> None:
        accounts = {**(extra or {}), **self.data["accounts"]}
        if accounts:
            print(ui.paint("Consultando tus cuentas...", "dim"), end="\r", flush=True)
            self.status |= snapshot(accounts, max_age_s, only)
            print("\x1b[K" if ui.interactive() else "", end="\r" if ui.interactive() else "", flush=True)

    def models(self, name: str) -> list[str]:
        return self.status.get(name, {}).get("models", [])

    def now(self, kind: str, level: str, work: dict | None = None) -> str:
        """Who would do this work at this moment."""
        config = self.config if work is None else {**self.config, "work": work}
        quota = Quota(config)
        try:
            return Router(config, quota).preview({"kind": kind, "difficulty": level})
        finally:
            quota.close()

    # -------------------------------------------------------------- accounts
    def accounts(self) -> None:
        cursor = 0
        while True:
            known = self.data["accounts"]
            found = {n: a for n, a in detect.accounts().items() if n not in known}
            rows = [(n, self.account_line(n)) for n in known]
            rows += [(n, f"{registry.get(a['tool'])['title']}, detectada y sin usar") for n, a in found.items()]
            rows += [("Añadir una cuenta", "otra suscripción u otra herramienta"), ("Actualizar cuotas", "")]
            index = ui.select("Cuentas y cuotas", rows, min(cursor, len(rows) - 1), back=True)
            if index is None:
                return
            cursor, names = index, [*known, *found]
            if index < len(known):
                self.account(names[index])
            elif index < len(names):
                self.include(names[index], found[names[index]])
            elif index == len(names):
                self.add_account()
            else:
                self.probe()

    def account_line(self, name: str) -> str:
        account, entry = self.data["accounts"][name], self.status.get(name)
        if not account.get("enabled", True):
            return "apagada"
        limit = self.config["accounts"][name].get("use_up_to", 100 - self.config["quota"]["reserve_pct"])
        return f"{describe_windows(entry) if entry else ''} · hasta el {limit:g}% · {account.get('max_parallel', 2)} a la vez"

    def include(self, name: str, account: dict) -> None:
        """Put a new account to work: at the end of the general list, or nobody would ever call it."""
        if name not in self.status:
            self.probe(extra={name: account}, only=[name])
        entry = self.status[name]
        if entry["error"] and not ui.confirm(f"{name} no responde ({entry['error'][:80]}). ¿Guardarla igualmente?", False):
            return
        self.data["accounts"][name] = {**account, "enabled": True}
        general = join_general(self.data, name, {n: self.models(n) for n in self.data["accounts"]})
        self.save()
        print(f"{ui.paint('✓', 'green')} {name} añadida. Orden general: {_chain(general)}")

    def add_account(self) -> None:
        tools = detect.tools()
        order = sorted(tools, key=lambda t: not tools[t])
        index = ui.select("¿De qué herramienta?", [
            (registry.get(t)["title"], ("" if tools[t] else "sin instalar") + (" experimental" if registry.get(t).get("experimental") else "")) for t in order], back=True)
        if index is None:
            return
        tool = order[index]
        manifest = registry.get(tool)
        if not tools[tool]:
            print(ui.paint(f"Instala antes {manifest['title']}" + (f": {manifest['install']}" if manifest.get("install") else "") + " y vuelve aquí.", "yellow"))
            return
        used = [n for n, a in self.data["accounts"].items() if a["tool"] == tool]
        if used and not manifest.get("profile_env"):
            print(ui.paint(f"{manifest['title']} solo admite una cuenta por usuario del sistema, y ya tienes {used[0]}.", "yellow"))
            return
        taken = {*self.data["accounts"], *detect.accounts()}
        name = tool if tool not in taken else next(f"{tool}-{n}" for n in range(2, 99) if f"{tool}-{n}" not in taken)
        name = io.slugify(ui.ask("Ponle un nombre corto", name))
        if name in self.data["accounts"]:
            print(ui.paint(f"Ya hay una cuenta llamada {name}.", "yellow"))
            return
        # The first account of a CLI without a known folder is the one it already uses for you.
        first = name == tool and not (manifest.get("profile_env") and manifest.get("home_glob"))
        existed = detect.has_profile(name)
        account = {"tool": tool} if first else detect.new_account(tool, name)
        print(f"Se abre el inicio de sesión de {manifest['title']}. Flock no ve tus credenciales.")
        if problem := detect.sign_in(account, self.data["accounts"]):
            print(ui.paint(f"{problem} No la he añadido: repite cuando quieras.", "yellow"))
            if not existed:  # Never throw away a login that was there before.
                detect.discard(name)
            return
        self.status.pop(name, None)
        self.include(name, account)
        if name not in self.data["accounts"] and not existed:
            detect.discard(name)

    def account(self, name: str) -> None:
        cursor = 0
        while name in self.data["accounts"]:
            account = self.data["accounts"][name]
            on, limit = account.get("enabled", True), account.get("use_up_to", 100 - self.config["quota"]["reserve_pct"])
            index = ui.select(name, [
                ("Apagar" if on else "Encender", "no se usará, pero se conserva" if on else ""),
                ("Cuánto puede gastar", f"hasta el {limit:g}% de cada límite"),
                ("Agentes a la vez", str(account.get("max_parallel", 2))),
                ("Cómo se mide la cuota", dict(QUOTA_MODES)[account.get("quota", "auto")]),
                ("Tipo de pago", "por uso (API)" if account.get("billing") == "api" else "suscripción"),
                ("Iniciar sesión otra vez", ""), ("Quitar de Flock", "no cierra tu sesión en la CLI")],
                cursor, note=[describe_windows(self.status[name])] if name in self.status else [], back=True)
            if index is None:
                return
            cursor = index
            if index == 0:
                account["enabled"] = not on
            elif index == 1:
                steps = [100, 90, 80, 70, 50, 30]
                at = ui.select("¿Hasta dónde puede llegar Flock?", [*(f"{s}%" for s in steps), "Otro"], steps.index(limit) if limit in steps else 1,
                               note=["Se mide sobre cada límite de la cuenta. Deja margen si también la usas tú."], back=True)
                if at is None:
                    continue
                account["use_up_to"] = steps[at] if at < len(steps) else ui.number("Porcentaje", limit, 1, 100)
            elif index == 2:
                account["max_parallel"] = int(ui.number("¿Cuántos agentes a la vez con esta cuenta?", account.get("max_parallel", 2), 1, 10))
            elif index == 3:
                modes = [m for m, _ in QUOTA_MODES]
                at = ui.select("¿Cómo se mide?", [("Automática", QUOTA_MODES[0][1]), ("Manual", QUOTA_MODES[1][1]), ("Híbrida", QUOTA_MODES[2][1])],
                               modes.index(account.get("quota", "auto")), back=True)
                if at is None:
                    continue
                if at:
                    account["windows"] = manual_windows(name)
                account["quota"] = modes[at]
                self.save()
                self.probe(only=[name])
            elif index == 4:
                account["billing"] = "subscription" if account.get("billing") == "api" else "api"
            elif index == 5:
                if problem := detect.sign_in(account, {n: x for n, x in self.data["accounts"].items() if n != name}):
                    print(ui.paint(f"{problem} Vuelve a iniciar sesión en {name}.", "yellow"))
                else:
                    quota = Quota(self.data)
                    quota.forget(name)
                    quota.close()
                self.probe(only=[name])
            elif ui.confirm(f"¿Quitar {name}?", False):
                self.forget(name)
            self.save()

    def forget(self, name: str) -> None:
        del self.data["accounts"][name]
        for kind, prefs in list(self.data.get("work", {}).items()):
            for level in cfg.DIFFICULTY:
                if level in prefs:
                    prefs[level] = [r for r in prefs[level] if r.partition("/")[0].partition("@")[0] != name]
                    if not prefs[level]:
                        del prefs[level]
            if not any(prefs.get(k) for k in cfg.DIFFICULTY):
                del self.data["work"][kind]

    # -------------------------------------------------------------- who does what
    def preferences(self) -> None:
        cursor, kinds = 0, list(self.titles)
        if not self.active():
            print(ui.paint("Antes añade una cuenta.", "yellow"))
            return
        while True:
            work = self.data.get("work", {})
            index = ui.select("¿Quién hace qué?", [(self.titles[k], _describe_work(k, work.get(k, {}))) for k in kinds], cursor, note=[KEEP_ORDER], back=True)
            if index is None:
                return
            cursor = index
            self.work(kinds[index])

    def work(self, kind: str) -> None:
        cursor = 0
        while True:
            prefs, levels = self.data.get("work", {}).get(kind, {}), _levels(kind)
            names = {"normal": "Trabajo normal" if len(levels) > 1 else "Quién y en qué orden", "advanced": "Trabajo avanzado"}
            empty = {"normal": "todas las cuentas" if kind == "general" else "como General", "advanced": "los normales, con más esfuerzo"}
            rows = [(names[v], _chain(prefs.get(v, [])) or empty[v]) for v in levels]
            if kind != "general":
                rows += [("Si no pueden", "espera a que puedan" if prefs.get("only") else "sigue con los generales"),
                         ("Volver a lo general", "borra lo especial de este trabajo")]
            note = [f"Ahora mismo {'lo haría' if len(levels) == 1 else 'el ' + ('normal' if v == 'normal' else 'avanzado') + ' lo haría'} {self.now(kind, v)}"
                    for v in levels]
            index = ui.select(self.titles[kind], rows, cursor, note=note, back=True)
            if index is None:
                return
            cursor = index
            if index < len(levels):
                routes = self.pick_order(kind, levels[index])
                if routes is not None:
                    save_work(kind, levels[index], routes)
            elif index == len(levels):
                if not prefs:
                    print(ui.paint("Primero elige quién lo hace.", "yellow"))
                    continue
                save_work(kind, "normal", None, not prefs.get("only"))
            else:
                for level in levels:
                    save_work(kind, level, [])
            self.data = cfg.read(paths.user_config())

    def pick_order(self, kind: str, level: str) -> list[str] | None:
        """Mark routes in order of preference. None if the person goes back."""
        chosen = list(self.data.get("work", {}).get(kind, {}).get(level, []))
        options = list(dict.fromkeys([*chosen, *(suggested(n, self.data["accounts"][n], self.models(n), level == "advanced") for n in self.active())]))
        title = f"{self.titles[kind]}{', trabajo avanzado' if level == 'advanced' else ''}: ¿quién va primero?"
        while True:
            rows = [(o, self.status.get(a := o.partition("/")[0].partition("@")[0]) and self.account_line(a) or "") for o in options]
            got = ui.multiselect(title, [*rows, ("Otro modelo...", "elige cuenta, modelo y esfuerzo")], [options.index(c) for c in chosen],
                                 order=True, note=[KEEP_ORDER], back=True, actions={len(options)})
            if got is None:
                return None
            if len(options) in got:
                if model := self.pick_model():
                    options = list(dict.fromkeys([*options, model]))
                    chosen = [*(c for c in chosen if c != model), model]
                continue
            chosen = [options[i] for i in got]
            if not chosen and kind == "general":
                print(ui.paint("Marca al menos uno con la barra espaciadora.", "yellow"))
                continue
            work = {**self.data.get("work", {})}
            work[kind] = {**work.get(kind, {}), level: chosen}
            answer = ui.select("¿Guardar?", ["Guardar", "Cambiar el orden"], note=[
                _chain(chosen) or "Como General", f"Ahora mismo lo haría {self.now(kind, level, work)}"], back=True)
            if answer is None:
                return None
            if answer == 0:
                return chosen

    def pick_model(self) -> str | None:
        active = self.active()
        at = ui.select("¿Con qué cuenta?", [(n, self.account_line(n)) for n in active], back=True) if len(active) > 1 else 0
        if at is None:
            return None
        name = active[at]
        account, models = self.data["accounts"][name], self.models(name)
        best = detect.best_model(account["tool"], models)
        if models:
            at = ui.select(f"¿Qué modelo de {name}?", [(m, "recomendado" if m == best else "") for m in models], models.index(best) if best in models else 0, back=True)
            if at is None:
                return None
            model = models[at]
        else:
            model = ui.ask(f"Modelo de {name} (vacío = el de la CLI)")
        efforts = registry.get(account["tool"]).get("efforts") or []
        words = {"low": "bajo: rápido y barato", "medium": "medio", "high": "alto: para lo difícil"}
        at = ui.select("¿Cuánto esfuerzo?", [(e, words.get(e, "")) for e in efforts], efforts.index("medium") if "medium" in efforts else 0, back=True) if efforts else -1
        if at is None:
            return None
        return name + (f"/{model}" if model else "") + (f"@{efforts[at]}" if efforts else "")

    # -------------------------------------------------------------- the rest
    def autonomy(self, echo: bool = False) -> None:
        at = ui.select("¿Cuánto quieres intervenir?", LEVELS, cfg.LEVELS.index(self.config["autonomy"]["level"]), back=not echo, echo=echo)
        if at is not None:
            self.data["autonomy"] = {**self.data.get("autonomy", {}), "level": cfg.LEVELS[at]}
            self.save()

    def packs(self, echo: bool = False) -> None:
        for name, (_, manifest) in packs.available().items():
            if echo and not manifest.get("suggested", True):
                continue  # The first time, only what most people want. The rest is in `flk config packs`.
            order = sorted(manifest["variants"], key=lambda v: v != manifest.get("default_variant"))
            current = self.data.get("packs", {}).get(name, "off" if not echo else order[0])
            at = ui.select(manifest["title"], [*((manifest["variants"][v]["title"], manifest["variants"][v].get("description", "")) for v in order),
                                               ("No usar", "se puede activar después")],
                           order.index(current) if current in order else len(order), note=[manifest["description"]], back=not echo, echo=echo)
            if at is None:
                return
            if at == len(order):
                self.data.setdefault("packs", {})[name] = "off"
                self.save()
                continue
            try:
                pack_admin.install(name, order[at])
            except ValueError as exc:
                print(ui.paint(f"{exc}\nRepítelo con: flk pack install {name}", "yellow"))
            self.data = cfg.read(paths.user_config())

    def advanced(self) -> None:
        cursor = 0
        while True:
            c, names = self.config, context.list_roles()
            index = ui.select("Avanzado", [
                ("Permisos de los agentes", dict(PERMISSIONS)[c["permissions"]]), ("Agentes a la vez, en total", str(c["limits"]["max_parallel"])),
                ("Presupuesto por trabajo", f"{c['limits']['max_budget_usd']:g} USD, solo cuentas de pago por uso"),
                ("Revisión de otro modelo", dict(CRITIC)[c["critic"]["mode"]]),
                ("Orden de las cuentas", "la que más cuota tenga" if c["quota"]["strategy"] == "balance" else "el que has elegido"),
                ("Roles", ", ".join(c["roles"]) or "ninguno: cada agente resuelve su tarea completa"),
                ("Ventana de los agentes", "se abre con cada trabajo" if c["view"]["window"] else "apagada: ábrela con flk view"),
                ("Dirigir Flock desde otra aplicación", "Claude Code, Codex o Cursor")], cursor, back=True)
            if index is None:
                return
            cursor = index
            if index in (0, 3):
                table = PERMISSIONS if index == 0 else CRITIC
                now = c["permissions"] if index == 0 else c["critic"]["mode"]
                at = ui.select("¿Qué pueden hacer en tu equipo?" if index == 0 else "¿Cuándo revisa otro modelo?", table, [k for k, _ in table].index(now), back=True)
                if at is None:
                    continue
                self.data |= {"permissions": table[at][0]} if index == 0 else {"critic": {**self.data.get("critic", {}), "mode": table[at][0]}}
            elif index == 1:
                value = int(ui.number("¿Cuántos agentes a la vez, como máximo?", c["limits"]["max_parallel"], 1, 20))
                self.data["limits"] = {**self.data.get("limits", {}), "max_parallel": value}
            elif index == 2:
                value = ui.number("USD por trabajo (0 = sin límite)", c["limits"]["max_budget_usd"], 0, 100_000)
                self.data["limits"] = {**self.data.get("limits", {}), "max_budget_usd": value}
            elif index == 4:
                value = "priority" if c["quota"]["strategy"] == "balance" else "balance"
                self.data["quota"] = {**self.data.get("quota", {}), "strategy": value}
            elif index == 5:
                keys = list(names)
                got = ui.multiselect("¿Qué roles puede asignar el planificador?", [(k, names[k]) for k in keys], [i for i, k in enumerate(keys) if k in c["roles"]],
                                     note=["Un rol da instrucciones. El modelo se elige en Quién hace qué."], back=True)
                if got is None:
                    continue
                self.data["roles"] = [keys[i] for i in got]
            elif index == 6:
                self.data["view"] = {**self.data.get("view", {}), "window": not c["view"]["window"]}
            else:
                apps = [k for k, folder in SKILL_TARGETS.items() if folder.parent.is_dir()]
                for i in ui.multiselect("¿Desde dónde?", apps, back=True) or []:
                    print(f"Instalada en {install_skill(SKILL_TARGETS[apps[i]])}")
            self.save()

    def check(self) -> None:
        from flock.setup import doctor
        doctor.run(git.toplevel(Path.cwd()))

    # -------------------------------------------------------------- entry points
    def loop(self) -> None:
        cursor, actions = 0, {"cuentas": self.accounts, "preferencias": self.preferences, "autonomia": self.autonomy, "packs": self.packs,
                              "avanzado": self.advanced, "probar": self.check}
        while True:
            index = ui.select("Flock · configuración", list(_sections(self.config).values()), cursor, back=True)
            if index is None:
                return
            cursor = index
            list(actions.values())[index]()
            self.data = cfg.read(paths.user_config())

    def tour(self) -> None:
        def step(number: int, title: str) -> None:
            print("\n" + ui.paint(f"{number} de 4  {title}", "bold", "cyan"))

        print(ui.paint("Flock", "bold") + " reparte el trabajo entre tus agentes. Cuatro preguntas y listo.")
        step(1, "Tus cuentas")
        while not self.active():
            found = detect.accounts()
            self.probe(extra=found)
            names = list(found)
            got = ui.multiselect("¿Cuáles puede usar Flock?", [
                (n, f"{registry.get(found[n]['tool'])['title']} · {describe_windows(self.status[n])}"
                    + (" · experimental" if registry.get(found[n]["tool"]).get("experimental") else "")) for n in names],
                [i for i, n in enumerate(names) if _worth_using(found[n], self.status[n])]) if names else []
            self.data["accounts"] = {names[i]: {**found[names[i]], "enabled": True} for i in got}
            if got:
                self.save()
                break
            print("Flock necesita al menos una cuenta." if names else "No he encontrado ninguna CLI con la sesión iniciada.")
            if not ui.confirm("¿Añadir una ahora?", True):
                raise ValueError("Cuando tengas una, vuelve a ejecutar: flk config")
            self.add_account()
        while ui.confirm("¿Añadir otra cuenta?", False):
            self.add_account()
        print(f"{ui.paint('✓', 'green')} Cuentas: {', '.join(self.active())}")

        step(2, "Quién hace el trabajo")
        self.data.setdefault("work", {}).setdefault("general", {}).setdefault(
            "normal", [suggested(n, self.data["accounts"][n], self.models(n)) for n in self.active()])
        routes = self.pick_order("general", "normal")
        save_work("general", "normal", routes or self.data["work"]["general"]["normal"])
        self.data = cfg.read(paths.user_config())
        print(f"{ui.paint('✓', 'green')} En general: {_chain(self.data['work']['general']['normal'])}")
        kinds = [k for k in self.titles if k != "general"]
        for i in ui.multiselect("¿Quieres a alguien concreto para algún trabajo? Si no, continúa", [self.titles[k] for k in kinds],
                                note=["Por ejemplo, tu mejor modelo de diseño para el frontend avanzado."]) or []:
            level = "normal"
            if len(_levels(kinds[i])) > 1:
                level = cfg.DIFFICULTY[ui.select(f"{self.titles[kinds[i]]}: ¿para cuál?", ["Para todo", "Solo para lo avanzado"])]
            if (routes := self.pick_order(kinds[i], level)) is not None:
                save_work(kinds[i], level, routes)
                self.data = cfg.read(paths.user_config())
                print(f"{ui.paint('✓', 'green')} {self.titles[kinds[i]]}: {_describe_work(kinds[i], self.data['work'].get(kinds[i], {}))}")

        step(3, "Autonomía")
        self.autonomy(echo=True)
        step(4, "Packs opcionales")
        self.packs(echo=True)
        print("\n" + summary(self.config))
        print("\n" + ui.paint("Listo.", "bold", "green") + " Entra en un proyecto y prueba: flk run \"lo que quieres construir\"")
        print("Para cambiar cualquier cosa: flk config")


def _tokens(text: str) -> int:
    """'2M', '1,5 millones', '500k' or '1.000.000', in tokens. 0 if there is no number."""
    match = re.match(r"\s*(\d[\d.,]*)\s*(millones|millón|millon|mill|m\b|mil|k)?", text, re.I)
    if not match:
        return 0
    number, unit = match[1].rstrip(".,"), (match[2] or "").lower()
    if not unit or re.fullmatch(r"\d{1,3}([.,]\d{3})+", number):
        number = re.sub(r"[.,]", "", number)
    try:
        return round(float(number.replace(",", ".")) * {"": 1, "k": 1000, "mil": 1000}.get(unit, 1_000_000))
    except ValueError:
        return 0


def manual_windows(name: str) -> list[dict]:
    """Ask for the limits of an account that cannot report them."""
    print(f"Límites de {name}. Flock descontará lo que gaste desde ahora.")
    out = []
    while True:
        label = ui.ask("  Nombre del límite", "semana" if not out else "5h")
        used = ui.number("  Porcentaje usado hasta ahora", 0, 0, 100)
        while True:
            try:
                left = io.parse_duration(ui.ask("  ¿Cuánto falta para que se reinicie? (3h, 2d)", "7d"))
                break
            except ValueError as exc:
                print(ui.paint(f"  {exc}", "yellow"))
        hours = ui.number("  ¿Cada cuántas horas se reinicia?", 168, 1, 8784)
        tokens = _tokens(ui.ask("  Tokens que incluye, más o menos (2M, 500k; vacío si no lo sabes)"))
        out.append({"name": label, "pool": "default", "used_pct": used, "hours": hours, "set_at": io.utc_now(),
                    "resets_at": io.iso(time.time() + left), **({"limit_tokens": tokens} if tokens else {})})
        if not ui.confirm("  ¿Tiene otro límite?", False):
            return out


def first_time() -> None:
    Menu().tour()


def run(section: str | None = None) -> None:
    menu = Menu()
    if not menu.active():
        menu.tour()
        return
    menu.probe(max_age_s=120)
    actions = {"cuentas": menu.accounts, "preferencias": menu.preferences, "autonomia": menu.autonomy, "packs": menu.packs,
               "avanzado": menu.advanced, "probar": menu.check}
    actions[section]() if section else menu.loop()


def automatic(*, level: str | None, permission: str | None, chosen_packs: dict, only: list[str] | None) -> None:
    """flk config --yes: detect everything, ask nothing. Accounts that do not answer stay off."""
    data = cfg.read(paths.user_config())
    known = data.get("accounts", {})
    accounts = {**detect.accounts(), **known}
    if only and (unknown := [n for n in only if n not in accounts]):
        raise ValueError(f"No encuentro estas cuentas: {', '.join(unknown)}. Detectadas: {', '.join(accounts) or 'ninguna'}")
    status = snapshot(accounts) if accounts else {}
    for name, account in accounts.items():
        account["enabled"] = name in only if only else _worth_using(account, status[name])
        print(f"  {'✓' if account['enabled'] else '·'} {name}: {describe_windows(status[name])}")
    active = [n for n, a in accounts.items() if a["enabled"]]
    if not active:
        raise ValueError("No hay ninguna cuenta utilizable. Inicia sesión en alguna CLI y repite: flk config")
    data |= {"accounts": accounts, "permissions": permission or data.get("permissions", "auto"),
             "autonomy": {**data.get("autonomy", {}), "level": level or data.get("autonomy", {}).get("level", "L1")}}
    if not data.get("work", {}).get("general"):
        data.setdefault("work", {})["general"] = {"normal": [suggested(n, accounts[n], status[n]["models"]) for n in active]}
    for name in (n for n in active if n not in known):
        join_general(data, name, {name: status[name]["models"]})
    _write(data)
    for name, variant in chosen_packs.items():
        pack_admin.enable(name, "off") if variant == "off" else pack_admin.install(name, variant)
    print(summary(cfg.load()))
