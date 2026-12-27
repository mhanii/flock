"""flk doctor: what works, what does not, and the command that fixes it. Spends no tokens."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import sys

from flock.adapters import registry
from flock.budget import probes
from flock.budget.quota import Quota
from flock.common import config as cfg, git, paths, ui
from flock.control import windows
from flock.setup import detect, pack_admin
from flock.setup.menu import describe_windows
from flock.verify import packs


def wrong_file(root: Path | None) -> Path:
    """The settings file to correct when they are not valid."""
    try:
        cfg.load()
    except ValueError:
        return paths.user_config()
    return paths.project_config(root) if root else paths.user_config()


def _repair(name: str, account: dict) -> str:
    if account["tool"] not in registry.manifests():
        return f"flk accounts remove {name}"
    if not registry.find_command(account["tool"], account.get("command")):
        return detect.how_to_install(account["tool"])
    return f"flk accounts login {name}"


def run(root: Path | None, why: str = "") -> int:
    failures = 0

    def line(ok: bool | None, name: str, detail: str = "", fix: str = "") -> None:
        nonlocal failures
        failures += ok is False
        mark = ui.paint("✓", "green") if ok else ui.paint("!", "yellow") if ok is None else ui.paint("✗", "red")
        print(f"{mark} {name}" + (f"  {ui.paint(detail, 'dim')}" if detail else "") + (f"\n    → {fix}" if fix and not ok else ""))

    line(sys.version_info >= (3, 11), "Python", sys.version.split()[0], "Flock necesita Python 3.11 o posterior")
    said = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout if shutil.which("git") else ""
    version = re.search(r"(\d+)\.(\d+)[\w.]*", said)
    line(bool(version) and (int(version[1]), int(version[2])) >= (2, 31), "Git", version[0] if version else "", "Instala Git 2.31 o posterior")
    try:
        config = cfg.load(root)
        line(True, "Configuración", str(paths.user_config()))
    except ValueError as exc:
        line(False, "Configuración", str(exc), f"Corrige {wrong_file(root)} y repite: flk doctor")
        return 1
    reason = windows.why_not(config)
    line(True if not reason else None, "Ventana de los agentes", reason, "Sin ella: flk watch, o flk view NOMBRE para seguir a uno")
    active = {n: a for n, a in config["accounts"].items() if a.get("enabled", True)}
    line(bool(active), "Cuentas", f"{len(active)} activas", f"flk accounts enable {next(iter(config['accounts']))}" if config["accounts"] else "flk config")
    quota = Quota(config)
    try:
        errors = probes.refresh(quota)
        for entry in quota.snapshot():
            if entry["account"] not in active:
                continue
            tool = registry.manifests().get(entry["tool"], {})
            error = errors.get(entry["account"])
            detail = describe_windows(entry) + (" · adaptador experimental" if tool.get("experimental") else "")
            line(False if error else True, f"  {entry['account']}", detail, _repair(entry["account"], active[entry["account"]]))
    finally:
        quota.close()
    own = cfg.read(paths.project_config(root)).get("packs", {}) if root else {}
    for name, variant in config["packs"].items():
        if variant and variant != "off":
            here = " --project" if name in own else ""
            try:
                variant = pack_admin.find(name, variant).variant
                fix = f"flk pack install {name} --variant {variant}{here}"
                ok = pack_admin.ready(name, variant)
                line(ok, f"Pack {name} ({variant})", "", fix)
                for account, settings in active.items() if ok else ():
                    if settings.get("env") and not pack_admin.ready(name, variant, settings["env"]):
                        line(False, f"  {account} no puede usarlo", "su perfil no encuentra lo instalado", fix)
            except ValueError as exc:
                line(False, f"Pack {name}", str(exc), f"flk pack {'enable' if name in packs.available() else 'disable'} {name}{here}")
    if config["verify"]["runner"] == "docker":
        ok = bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0
        line(ok and bool(config["verify"]["image"]), "Docker", config["verify"]["image"] or "falta verify.image",
             "Arranca Docker y define verify.image, o usa verify.runner = \"host\"")
    if config["github"]["enabled"]:
        ok = bool(shutil.which("gh")) and subprocess.run(["gh", "auth", "status"], capture_output=True).returncode == 0
        line(ok, "GitHub", "bus entre equipos", "Instala gh y ejecuta: gh auth login")
    if root is None:
        line(None, "Proyecto", why or "esta carpeta no es un repositorio", "" if why else "flk init")
    else:
        line(bool(git.head(root)), "Proyecto", str(root), "flk init")
    return int(bool(failures))
