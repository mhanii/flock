"""flk setup: accounts, quota, models, autonomy and packs. Every answer can be changed later."""
from __future__ import annotations

from pathlib import Path
import shutil
import time

from flock.adapters import registry
from flock.budget import probes
from flock.budget.quota import Quota
from flock.common import config as cfg, io, paths, ui
from flock.setup import detect, pack_admin
from flock.verify import context, packs

HEADER = "Configuración de Flock. Se puede editar a mano o repetir con: flk setup"
LEVELS = [("L0  Manual", "apruebas el plan y cada entrega"), ("L1  Colaborativo", "apruebas el plan y la fusión (recomendado)"),
          ("L2  Supervisado", "solo te pregunta si algo se atasca, y al fusionar"),
          ("L3  Autónomo", "trabaja sin preguntar hasta la fusión")]
PERMISSIONS = [("auto", "cada CLI revisa las acciones de riesgo por su cuenta (recomendado)"),
               ("sandbox", "solo escribe en su carpeta; sin red en Codex, no puede instalar dependencias"),
               ("bypass", "sin límites: puede ejecutar cualquier comando con tu usuario")]
SKILL_TARGETS = {"Claude Code": Path.home() / ".claude/skills", "Codex": Path.home() / ".codex/skills",
                 "Cursor": Path.home() / ".cursor/skills"}


def _step(number: int, title: str) -> None:
    print("\n" + ui.paint(f"{number}/5  {title}", "bold", "cyan"))


def describe_windows(entry: dict) -> str:
    if entry["error"]:
        return entry["error"][:70]
    return ", ".join(f"{'' if w['pool'] == 'default' else w['pool'] + ' '}{w['window']} {w['used_pct']:.0f}% usado"
                     for w in entry["windows"]) or "sin datos de cuota"


def _ready(account: dict, entry: dict) -> bool:
    """Worth switching on by default: it answers, and its adapter has been tested for real."""
    return not entry["error"] and account.get("enabled", not registry.get(account["tool"]).get("experimental"))


def _probe(accounts: dict) -> dict[str, dict]:
    quota = Quota(cfg.merge(cfg.DEFAULTS, {"accounts": accounts}))
    try:
        probes.refresh(quota)
        return {e["account"]: e for e in quota.snapshot()}
    finally:
        quota.close()


def manual_windows(name: str) -> list[dict]:
    """Ask for the limits of an account that cannot report them."""
    print(f"Límites de {name}. Flock descontará lo que gaste a partir de ahora.")
    out = []
    while True:
        label = ui.ask("  Nombre del límite (semana, 5h...)", "semana" if not out else "")
        if not label:
            return out
        used = float(ui.ask("  Porcentaje usado hasta ahora", "0").rstrip("%").replace(",", "."))
        resets = ui.ask("  ¿Cuándo se reinicia? (p. ej. 3h, 2d)", "7d")
        hours = float(ui.ask("  ¿Cada cuántas horas se reinicia?", "168").replace(",", "."))
        tokens = ui.ask("  Tokens totales aproximados del límite (vacío si no lo sabes)")
        out.append({"name": label, "pool": "default", "used_pct": used, "hours": hours, "set_at": io.utc_now(),
                    "resets_at": io.iso(time.time() + io.parse_duration(resets)),
                    **({"limit_tokens": int(float(tokens.replace(".", "").replace("_", "")))} if tokens else {})})
        if not ui.confirm("  ¿Añadir otro límite a esta cuenta?", False):
            return out


def _accounts(old: dict) -> tuple[dict, dict]:
    _step(1, "Cuentas")
    installed = detect.tools()
    missing = [registry.get(t)["title"] for t, path in installed.items() if not path]
    proposals = {**detect.accounts(), **old}
    while True:
        if not proposals:
            print("No he encontrado ninguna CLI con la sesión iniciada.")
        status = _probe(proposals) if proposals else {}
        names = list(proposals)
        picked = ui.multiselect("¿Qué cuentas puede usar Flock?", [
            (n, f"{registry.get(proposals[n]['tool'])['title']} · {describe_windows(status[n])}"
                + (" · experimental" if registry.get(proposals[n]["tool"]).get("experimental") else "")) for n in names
        ], {i for i, n in enumerate(names) if _ready(proposals[n], status[n])}) if names else []
        chosen = {n: {**proposals[n], "enabled": i in picked} for i, n in enumerate(names) if i in picked or n in old}
        if missing:
            print(ui.paint(f"Sin instalar: {', '.join(missing)}", "dim"))
        several = [t for t, path in installed.items() if path and registry.get(t).get("home_env")]
        if not several or not ui.confirm("¿Añadir otra cuenta e iniciar sesión ahora?", not picked):
            return chosen, status
        tool = several[ui.select("¿De qué herramienta?", [registry.get(t)["title"] for t in several])]
        number = next(n for n in range(2, 99) if f"{tool}-{n}" not in proposals)
        name = io.slugify(ui.ask("Nombre de la cuenta", f"{tool}-{number}"))
        proposals[name] = detect.new_account(tool, name)
        detect.login(proposals[name])


def _quota(accounts: dict, status: dict) -> None:
    _step(2, "Cuotas")
    for name, account in accounts.items():
        if not account["enabled"]:
            continue
        automatic = bool(status[name]["windows"]) and account.get("quota", "auto") != "manual"
        print(f"\n{ui.paint(name, 'bold')}: {describe_windows(status[name])}")
        mode = ui.select("¿Cómo se controla su cuota?", [
            ("Automática", "Flock la consulta a la CLI, sin gastar tokens" if automatic else "esta CLI no la informa ahora"),
            ("Manual", "la escribes tú y Flock descuenta el uso"),
            ("Híbrida", "automática, y la manual como respaldo si la consulta falla")],
            {"auto": 0, "manual": 1, "hybrid": 2}[account.get("quota", "auto")])
        account["quota"] = ("auto", "manual", "hybrid")[mode]
        if mode and (not account.get("windows") or ui.confirm("¿Actualizar sus límites?", False)):
            account["windows"] = manual_windows(name)


def _pick_model(name: str, account: dict, models: list[str], title: str) -> str:
    if not models:
        model = ui.ask(f"{title} Modelo para {name} (vacío = el de la CLI)")
    else:
        best = detect.best_model(account["tool"], models)
        options = [*models, "El predeterminado de la CLI"]
        index = ui.select(title, [(m, "recomendado" if m == best else "") for m in options],
                          options.index(best) if best in options else 0)
        model = models[index] if index < len(models) else ""
    efforts = registry.get(account["tool"]).get("efforts") or []
    effort = efforts[ui.select("Esfuerzo de razonamiento", efforts, efforts.index("medium") if "medium" in efforts else 0)] if efforts else ""
    return name + (f"/{model}" if model else "") + (f"@{effort}" if effort else "")


def default_routes(accounts: dict, status: dict) -> list[str]:
    out = []
    for name, account in accounts.items():
        if account["enabled"]:
            model = detect.best_model(account["tool"], status[name]["models"])
            effort = "medium" if registry.get(account["tool"]).get("efforts") else ""
            out.append(name + (f"/{model}" if model else "") + (f"@{effort}" if effort else ""))
    return out


def _models(accounts: dict, status: dict, old: dict) -> tuple[dict, dict]:
    _step(3, "Modelos y roles")
    active = [n for n, a in accounts.items() if a["enabled"]]
    suggested = default_routes(accounts, status)
    routes, roles = {"default": suggested}, {}
    if not active:
        return routes, roles
    how = ui.select("¿Qué modelos usarán los agentes?", [
        ("Recomendados", ", ".join(suggested)),
        ("Elegir uno por cuenta", "y en qué orden se usan las cuentas"),
        *([("Mantener los actuales", ", ".join(old["routes"]["default"]))] if old.get("routes", {}).get("default") else [])])
    if how == 1:
        left, routes["default"] = list(active), []
        while left:
            index = ui.select("¿Qué cuenta se usa primero?" if not routes["default"] else "¿Y después?", left) if len(left) > 1 else 0
            name = left.pop(index)
            routes["default"].append(_pick_model(name, accounts[name], status[name]["models"], f"Modelo de {name}"))
    elif how == 2:
        routes = old["routes"]
    if ui.confirm("¿Usar un modelo concreto para reintentar cuando falle una comprobación? (si no, sube el esfuerzo)", False):
        name = active[ui.select("Cuenta", active)] if len(active) > 1 else active[0]
        routes["escalated"] = [_pick_model(name, accounts[name], status[name]["models"], "Modelo reforzado")]
    names = context.list_roles()
    if ui.confirm("¿Usar roles? Son opcionales: un agente sin rol resuelve la tarea completa", bool(old.get("roles"))):
        keys = list(names)
        picked = ui.multiselect("¿Qué roles puede asignar el planificador?", [(k, names[k]) for k in keys],
                                {i for i, k in enumerate(keys) if k in old.get("roles", {})})
        for index in picked:
            choice = ui.select(f"Modelo para {names[keys[index]]}", ["El mismo que los demás", "Elegir"])
            route = []
            if choice:
                name = active[ui.select("Cuenta", active)] if len(active) > 1 else active[0]
                route = [_pick_model(name, accounts[name], status[name]["models"], "Modelo")]
            roles[keys[index]] = {"route": route}
    return routes, roles


def _packs(old: dict) -> dict:
    _step(5, "Packs opcionales")
    out = {}
    for name, (_, manifest) in packs.available().items():
        variants = list(manifest["variants"])
        order = sorted(variants, key=lambda v: v != manifest.get("default_variant"))
        options = [(manifest["variants"][v].get("title", v), manifest["variants"][v].get("description", "")) for v in order]
        current = old.get(name, manifest.get("default_variant"))
        picked = ui.select(f"{manifest['title']}: {manifest['description']}", [*options, ("No instalar", "se puede añadir después")],
                           order.index(current) if current in order else len(order))
        out[name] = order[picked] if picked < len(order) else "off"
    return out


def install_skill(target: Path) -> Path:
    """Teach another agent app to drive this team with the same commands."""
    destination = target / "flock"
    shutil.copytree(paths.DATA / "skills" / "flock", destination, dirs_exist_ok=True)
    return destination


def run() -> None:
    old = cfg.read(paths.user_config())
    print(ui.paint("Flock", "bold") + " coordina a tus agentes de programación como un equipo.")
    accounts, status = _accounts(old.get("accounts", {}))
    _quota(accounts, status)
    routes, roles = _models(accounts, status, old)
    _step(4, "Autonomía")
    level = cfg.LEVELS[ui.select("¿Cuánto quieres intervenir?", LEVELS,
                                 cfg.LEVELS.index(old.get("autonomy", {}).get("level", "L1")))]
    names = [p[0] for p in PERMISSIONS]
    permission = names[ui.select("¿Qué pueden hacer los agentes en tu equipo?", PERMISSIONS, names.index(old.get("permissions", "auto")))]
    parallel = int(ui.ask("¿Cuántos agentes a la vez, como máximo?", str(old.get("limits", {}).get("max_parallel", 3))))
    chosen = _packs(old.get("packs", {}))
    data = {**old, "permissions": permission, "accounts": accounts, "routes": routes, "roles": roles,
            "autonomy": {"level": level}, "limits": {**old.get("limits", {}), "max_parallel": max(1, parallel)}}
    save(data, chosen)
    apps = [k for k, folder in SKILL_TARGETS.items() if folder.parent.is_dir()]
    for index in ui.multiselect("¿Desde qué aplicaciones quieres poder dirigir a Flock?", apps) if apps else []:
        print(f"  {install_skill(SKILL_TARGETS[apps[index]])}")
    print("\n" + ui.paint("Listo.", "bold", "green") + " Entra en un proyecto y prueba: flk run \"lo que quieres construir\"")


def save(data: dict, chosen_packs: dict) -> None:
    problems = cfg.validate(cfg.merge(cfg.DEFAULTS, data))
    if problems:
        raise ValueError("\n".join(problems))
    cfg.save(paths.user_config(), {**data, "packs": {**data.get("packs", {}), **{k: "off" for k in chosen_packs}}}, HEADER)
    print(ui.paint(f"Guardado en {paths.user_config()}", "dim"))
    for name, variant in chosen_packs.items():
        if variant == "off":
            continue
        try:
            pack_admin.install(name, variant)
        except ValueError as exc:
            print(ui.paint(f"{exc}\nPuedes repetirlo con: flk pack install {name}", "yellow"))


def automatic(*, level: str | None, permission: str | None, chosen_packs: dict, only: list[str] | None) -> None:
    """flk setup --yes: detect everything, ask nothing. Accounts that do not answer stay disabled."""
    old = cfg.read(paths.user_config())
    accounts = {**detect.accounts(), **old.get("accounts", {})}
    if only:
        if unknown := [n for n in only if n not in accounts]:
            raise ValueError(f"No encuentro estas cuentas: {', '.join(unknown)}. Detectadas: {', '.join(accounts) or 'ninguna'}")
    status = _probe(accounts) if accounts else {}
    for name, account in accounts.items():
        account["enabled"] = name in only if only else _ready(account, status[name])
        print(f"  {'✓' if account['enabled'] else '·'} {name}: {describe_windows(status[name])}")
    if not any(a["enabled"] for a in accounts.values()):
        raise ValueError("No hay ninguna cuenta utilizable. Inicia sesión en alguna CLI y repite: flk setup")
    routes = old.get("routes") or {"default": default_routes(accounts, status)}
    save({**old, "accounts": accounts, "routes": routes, "permissions": permission or old.get("permissions", "auto"),
          "autonomy": {"level": level or old.get("autonomy", {}).get("level", "L1")}}, chosen_packs or old.get("packs", {}))
    print("Modelos: " + ", ".join(routes["default"]))
