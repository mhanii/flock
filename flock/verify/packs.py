"""Optional domain packs. The core knows this contract and nothing about any particular pack."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import threading

from flock.common import gate, io, paths, proc, schema
from flock.verify import scope


@dataclass(frozen=True)
class Pack:
    path: Path
    manifest: dict
    variant: str

    @property
    def id(self) -> str:
        return self.manifest["id"]

    @property
    def gates(self) -> list[dict]:
        wanted = self.manifest["variants"][self.variant]["gates"]
        return [g for g in self.manifest["gates"] if g["id"] in wanted]

    @property
    def protected(self) -> list[str]:
        return self.manifest.get("protected_files", [])

    @property
    def rules(self) -> str:
        name = self.manifest.get("rules")
        return (self.path / name).read_text(encoding="utf-8").strip() if name else ""

    @property
    def code_guides(self) -> list[str]:
        """What the final code review should also know about this kind of work."""
        return [(self.path / f).read_text(encoding="utf-8").strip() for f in self.manifest.get("code_review", [])]

    def applies(self, task: dict, changed: list[str] = ()) -> bool:
        """The planner asked for it, or the change touches the kind of file the pack is about. With no kind of file, only if asked."""
        kinds = ["**/" + p for p in self.manifest["applies_to"]]
        return self.id in (task.get("packs") or []) or any(
            kinds and scope.allowed(f, kinds) for f in changed
            if not f.lower().endswith((".lock", "lock.json", "lock.yaml")))

    def run(self, argv: list[str], cwd: Path, values: dict, timeout: float = 120, env: dict | None = None,
            stop: threading.Event | None = None) -> proc.Done:
        table = {"python": sys.executable, "pack": str(self.path), "variant": self.variant,
                 "workspace": str(cwd), **values}
        for key, value in table.items():
            argv = [a.replace("{" + key + "}", str(value)) for a in argv]
        root = str(Path(__file__).resolve().parents[2])
        env = proc.clean_env({**(env or {}), "PYTHONPATH": os.pathsep.join(filter(None, (root, os.environ.get("PYTHONPATH")))),
                              "PYTHONDONTWRITEBYTECODE": "1", "FLOCK_HOME": str(paths.user_home())})
        return proc.run(argv, cwd=cwd, timeout=timeout, env=env, stop=stop)

    def hook(self, name: str, cwd: Path, values: dict) -> str:
        """Output of an optional hook. A broken pack must not stop the work, so errors become ''."""
        argv = (self.manifest.get("hooks") or {}).get(name)
        done = self.run(argv, cwd, values) if argv else None
        return done.output.strip() if done and done.code == 0 else ""

    @property
    def direction(self) -> dict | None:
        """An optional choice that a model prepares and a person makes before the pack's first task."""
        return self.manifest.get("direction")

    def direct(self, step: str, cwd: Path, values: dict, timeout: float = 240) -> proc.Done:
        if values.get("note_file"):  # What a person says can be longer than a command line.
            io.atomic_write_text(Path(values["note_file"]), values.get("note") or "")
        return self.run(self.direction[step], cwd, values, timeout)

    def run_gate(self, spec: dict, cwd: Path, values: dict, stop: threading.Event | None = None) -> dict:
        done = self.run(spec["command"], cwd, values, timeout=spec.get("timeout_s", 120), stop=stop)
        lines = [ln for ln in done.output.splitlines() if ln.startswith("{")]
        res = io.find_json_object(lines[-1]) if lines else None
        problems = schema.check(res, "gate_result") if res else ["sin resultado"]
        if problems:
            return gate.result(spec["id"], "ESCALATE", f"El gate no devolvió un resultado válido ({problems[0]}).\n"
                               + done.output[-1500:], issues=[gate.issue("pack.broken", problems[0])])
        return res


def available(root: Path | None = None) -> dict[str, tuple[Path, dict]]:
    found = {}
    for folder in paths.packs_dirs(root):
        for file in sorted(folder.glob("*/pack.json")):
            manifest = json.loads(file.read_text(encoding="utf-8"))
            problems = schema.check(manifest, "pack_manifest")
            if problems:
                raise ValueError(f"Pack no válido {file}: {'; '.join(problems[:3])}")
            found[manifest["id"]] = (file.parent, manifest)
    return found


def enabled(config: dict, root: Path | None = None) -> list[Pack]:
    """Packs switched on in [packs], e.g. frontend = "full". false or "off" disables one."""
    wanted = {k: v for k, v in config["packs"].items() if v and v != "off"}
    if not wanted:
        return []
    found, out = available(), []
    for name, variant in wanted.items():
        if name not in found:
            raise ValueError(f"El pack '{name}' está activado pero no existe. Disponibles: {', '.join(found) or 'ninguno'}")
        path, manifest = found[name]
        variant = manifest.get("default_variant") if variant is True else variant
        if variant not in manifest["variants"]:
            raise ValueError(f"El pack '{name}' no tiene la variante '{variant}': {', '.join(manifest['variants'])}")
        out.append(Pack(path, manifest, variant))
    return out
