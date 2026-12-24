"""Install Playwright, axe and Chromium for the visual check, outside every project."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys

from flock.common import paths, proc

PROBE = ("const p = require('playwright').chromium.executablePath();"
         "process.exit(require('fs').existsSync(p) ? 0 : 3)")


def node_home() -> Path:
    return paths.user_home() / "node"


def node_env(modules: Path) -> dict:
    return proc.clean_env({"NODE_PATH": os.pathsep.join([str(modules), str(node_home() / "node_modules")])})


def ready(modules: Path) -> bool:
    """True when this node_modules has Playwright and the Chromium build it expects."""
    if not (modules / "playwright").is_dir():
        return False
    return proc.run(["node", "-e", PROBE], cwd=modules, timeout=30, env=node_env(modules)).code == 0


def _step(title: str, argv: list[str], timeout: float) -> bool:
    print(f"{title}...", flush=True)
    done = proc.run(argv, cwd=node_home(), timeout=timeout)
    if done.code:
        print(f"Error: ha fallado `{' '.join(argv)}`.\n{done.output[-1500:].strip()}")
    return done.code == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Only report whether it is installed")
    args = parser.parse_args()
    if not shutil.which("node") or not shutil.which("npm"):
        print("Falta Node.js. Instálalo desde https://nodejs.org y repite el comando.")
        return 1
    home = node_home()
    if ready(home / "node_modules"):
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
    if not ok or not ready(home / "node_modules"):
        print("La instalación no se ha completado.")
        return 1
    print(f"Listo. La revisión visual está instalada en {home}.")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
