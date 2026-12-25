"""Install Playwright, axe and Chromium for the visual check, outside every project."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from flock.common import paths, proc

import detector

# Open it for real: on Linux the browser can be downloaded and still lack system libraries.
PROBE = ("require('playwright').chromium.launch().then(b => b.close()).then(() => process.exit(0), "
         "e => { console.error(String(e).slice(0, 4000)); process.exit(3) })")
MIN_NODE = 20


def node_home() -> Path:
    return paths.user_home() / "node"


def _browsers() -> dict:
    """Outside Windows, Playwright looks for its browser under HOME, and some accounts have a HOME of their own."""
    if sys.platform == "win32" or os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return {}
    import pwd
    cache = Path("Library/Caches" if sys.platform == "darwin" else ".cache") / "ms-playwright"
    try:
        real = Path(pwd.getpwuid(os.getuid()).pw_dir) / cache
    except KeyError:  # A container may run as a user without a name.
        return {}
    here = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright" if sys.platform != "darwin" else Path.home() / cache
    return {"PLAYWRIGHT_BROWSERS_PATH": str(real)} if real.is_dir() and not here.is_dir() else {}


def node_env(modules: Path) -> dict:
    return proc.clean_env({"NODE_PATH": os.pathsep.join([str(modules), str(node_home() / "node_modules")]), **_browsers()})


def ready(modules: Path) -> bool:
    """True when this node_modules has Playwright and its Chromium opens."""
    return (modules / "playwright").is_dir() and _open(modules).code == 0


def _open(modules: Path) -> proc.Done:
    return proc.run(["node", "-e", PROBE], cwd=modules, timeout=60, env=node_env(modules))


def _node_version() -> int:
    if not proc.which("node") or not proc.which("npm"):
        return 0
    text = proc.run(["node", "--version"], cwd=Path.cwd(), timeout=20).output.strip().lstrip("v")
    return int(text.split(".")[0]) if text.split(".")[0].isdigit() else 0


def _step(title: str, argv: list[str], timeout: float) -> bool:
    print(f"{title}...", flush=True)
    done = proc.run(argv, cwd=node_home(), timeout=timeout)
    if done.code:
        print(f"Error: ha fallado `{' '.join(argv)}`.\n{done.output[-1500:].strip()}")
    return done.code == 0


def _extras() -> bool:
    """Design help that is too big to travel with Flock. Without it the pack still works, so a failure only prints its reason."""
    import taste
    detector.install()
    taste.install()
    return True


def main() -> int:
    import taste  # Here, because it uses this module.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Only report whether it is installed")
    args = parser.parse_args()
    version = _node_version()
    if version < MIN_NODE:
        print((f"Tu Node.js es el {version} y hace falta el {MIN_NODE} o posterior." if version else "Falta Node.js.")
              + " Instálalo desde https://nodejs.org y repite el comando.")
        return 1
    home = node_home()
    if ready(home / "node_modules") and (detector.program() and taste.ready() or not args.check and _extras()):
        print(f"La revisión visual está lista ({home}).")
        return 0
    if args.check:
        print("La revisión visual no está instalada. Instálala con: flk pack install frontend")
        return 1
    home.mkdir(parents=True, exist_ok=True)
    ok = (_step("Instalando Playwright y axe", ["npm", "install", "--prefix", str(home), "--no-audit", "--no-fund",
                                               "playwright", "@axe-core/playwright"], 600)
          and _step("Descargando Chromium (unos 150 MB la primera vez)",
                    ["npx", "--prefix", str(home), "playwright", "install", "chromium"], 1200))
    opened = _open(home / "node_modules") if ok else None
    if opened is None or opened.code:
        if opened and sys.platform == "linux":
            print("Chromium está descargado, pero a tu sistema le faltan librerías para abrirlo. Instálalas y repite el comando:\n"
                  f"  sudo npx --prefix {home} playwright install-deps chromium")
        else:
            print("La instalación no se ha completado." + (f"\n{opened.output[-600:]}" if opened else ""))
        return 1
    _extras()
    print(f"Listo. La revisión visual está instalada en {home}.")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
