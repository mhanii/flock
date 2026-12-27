"""What a job has produced, whatever it was about: changes, documents, pictures, checks and prototypes to try."""
from __future__ import annotations

import json
from pathlib import Path

from flock.common import git, paths
from flock.control.session import Session

IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
DOCUMENTS = (".md", ".txt", ".rst")
MAX_TEXT = 400_000


def _branch(session: Session, run: dict) -> str | None:
    """Where its work is: its own branch, or its last commit once it was merged and cleaned."""
    if git.ok(session.root, "rev-parse", "-q", "--verify", f"refs/heads/{run['branch']}"):
        return run["branch"]
    if run["status"] != "merged":
        return None
    return session.store.meta(f"tip:{run['id']}") or run["base_branch"]  # Older jobs did not write it down.


def _files(session: Session, run: dict, branch: str | None) -> list[dict]:
    if not branch or not run["base_sha"]:
        return []
    out = []
    for row in git.out(session.root, "diff", "--numstat", "--no-renames", f"{run['base_sha']}...{branch}").splitlines():
        added, removed, name = row.split("\t", 2)
        out.append({"name": name, "added": int(added) if added != "-" else None, "removed": int(removed) if removed != "-" else None,
                    "document": name.lower().endswith(DOCUMENTS)})
    return out


def pictures(session: Session, run_id: str) -> list[dict]:
    """The last pictures of each task's pages. Only files that Flock itself made for this job."""
    home, latest = (paths.state_dir(session.root) / "runs" / run_id).resolve(), {}
    for g in session.checks(run_id):
        shown = [Path(p) for p in g["evidence"]]
        if shown := [p for p in shown if p.suffix.lower() in IMAGES and p.is_file() and home in p.resolve().parents and not p.name.startswith("fresh_")]:
            latest[(g["task_id"], g["gate"])] = shown
    keys = {t["id"]: t["key"] for t in session.store.tasks(run_id)}
    return [{"task": keys.get(task, "conjunto"), "name": p.name, "path": p.resolve().relative_to(home).as_posix()} for (task, _), found in latest.items() for p in found]


def prototypes(session: Session, run_id: str) -> list[dict]:
    """The small versions of a direction, with the folder of each."""
    state = json.loads(session.store.meta(f"direction:{run_id}") or "{}")
    return [{"choice": int(n), "name": state["options"][int(n) - 1].partition(". ")[2], "folder": folder, "chosen": state.get("choice") == int(n)}
            for n, folder in sorted(state.get("prototypes", {}).items()) if (Path(folder) / "index.html").is_file()]


def of(session: Session, run: dict) -> dict:
    files = _files(session, run, _branch(session, run))
    return {"run": run["id"], "summary": run["summary"], "files": files, "documents": [f["name"] for f in files if f["document"]],
            "pictures": pictures(session, run["id"]), "prototypes": [{k: v for k, v in p.items() if k != "folder"} for p in prototypes(session, run["id"])]}


def text(session: Session, run: dict, name: str) -> str:
    """One file as the job left it."""
    branch = _branch(session, run)
    if name not in {f["name"] for f in _files(session, run, branch)}:
        raise ValueError(f"'{name}' no es de este trabajo")
    return git.out(session.root, "show", f"{branch}:{name}")[:MAX_TEXT]


def diff(session: Session, run: dict, name: str | None = None) -> str:
    branch = _branch(session, run)
    return git.out(session.root, "diff", f"{run['base_sha']}...{branch}", *(["--", name] if name else []))[:MAX_TEXT] if branch else ""


def log(session: Session, run: dict, key: str, checks: bool = False) -> str:
    """The latest record of an agent, or of the checks of its work."""
    if key not in {t["key"] for t in session.store.tasks(run["id"])}:
        raise ValueError(f"No existe '{key}' en este trabajo")
    folder = paths.state_dir(session.root) / "runs" / run["id"] / key
    found = sorted((p for p in folder.glob("*.log") if checks == ("_" in p.stem)), key=lambda p: p.stat().st_mtime) if folder.is_dir() else []
    if not found:
        return ""
    with open(found[-1], "rb") as file:
        file.seek(max(0, file.seek(0, 2) - 4 * MAX_TEXT - 3))  # A character is at most 4 bytes, and the first may be cut.
        seen = file.read().decode("utf-8", "replace")
    return seen.replace("\r\n", "\n").replace("\r", "\n")[-MAX_TEXT:]
