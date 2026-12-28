"""Install, check and switch packs."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile

from flock.common import config as cfg, io, paths, proc
from flock.verify import packs


def _pack(name: str, variant: str | None) -> packs.Pack:
    found = packs.available()
    if name not in found:
        raise ValueError(f"No existe el pack '{name}'. Disponibles: {', '.join(found) or 'ninguno'}")
    path, manifest = found[name]
    variant = variant or manifest.get("default_variant") or next(iter(manifest["variants"]))
    if variant not in manifest["variants"]:
        raise ValueError(f"'{name}' tiene estas variantes: {', '.join(manifest['variants'])}")
    return packs.Pack(path, manifest, variant)


def ready(name: str, variant: str, env: dict | None = None) -> bool:
    """Whether what the variant needs (a browser, for example) is installed. `env`: as seen from an account with its own profile."""
    pack = _pack(name, variant)
    check = pack.manifest["variants"][variant].get("check")
    return not check or pack.run(check, Path(tempfile.gettempdir()), {}, timeout=60, env=env).code == 0


def install(name: str, variant: str | None = None, *, project: Path | None = None) -> str:
    """Install the variant's requirements and enable it, for the user or only for one project."""
    pack = _pack(name, variant)
    spec = pack.manifest["variants"][pack.variant]
    missing = [r for r in spec.get("requires", []) if not proc.which(r)]
    if missing:
        raise ValueError(f"La variante '{pack.variant}' necesita {', '.join(missing)}. Instálalo o usa otra variante")
    if spec.get("install") and not ready(name, pack.variant):
        argv = [a.replace("{python}", sys.executable).replace("{pack}", str(pack.path)) for a in spec["install"]]
        root = str(Path(__file__).resolve().parents[2])
        env = proc.clean_env({"PYTHONPATH": root, "FLOCK_HOME": str(paths.user_home())})
        if subprocess.run(argv, env=env).returncode:
            raise ValueError(f"No se pudo instalar '{name}'")
    enable(name, pack.variant, project=project)
    return pack.variant


def enable(name: str, variant: str, *, project: Path | None = None) -> None:
    if variant != "off":
        _pack(name, variant)
    target = paths.project_config(project) if project else paths.user_config()
    if project and not io.inside(project, target):  # Saving follows links, because the person may have theirs in another folder.
        raise ValueError(f"{target} es un enlace a un archivo de fuera del proyecto. Míralo y bórralo antes de cambiar la configuración")
    cfg.update(target, {"packs": {name: variant}}, "" if project else cfg.HEADER)
