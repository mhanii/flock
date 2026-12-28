"""Real sites as teachers: photographed on this computer, kept in the user's cache and never shipped with the pack."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import time

from flock.common import io, paths, proc

import install

PACK = Path(__file__).resolve().parent
KEEP_DAYS, RETRY_DAYS = 60, 3
PER_SHEET = 9
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
URL = re.compile(r"https?://[^\s<>\"')\]]+")


def folder() -> Path:
    return paths.user_home() / "references"


def library() -> list[dict]:
    return io.read_json(PACK / "references.json", [])


def _index() -> dict:
    return io.read_json(folder() / "index.json", {}) or {}


def image(site_id: str) -> Path | None:
    file = folder() / f"{site_id}.jpg"
    return file if re.fullmatch(r"[\w.-]+", site_id) and file.is_file() else None  # DESIGN.md, which names them, may be of anybody.


def _node(name: str, config: dict, timeout: float) -> list[dict]:
    """Run the browser script. A failure only means fewer pictures."""
    modules = install.node_home() / "node_modules"
    if not (modules / "playwright").is_dir():
        return []
    file = folder() / f"{name}.json"
    result = file.with_suffix(".result.json")
    result.unlink(missing_ok=True)
    io.write_json(file, config)
    proc.run(["node", str(PACK / "references.cjs"), str(file)], cwd=folder(), timeout=timeout, env=install.node_env(modules))
    return io.read_json(result, []) or []


def ensure(sites: list[dict], limit_s: int = 100) -> dict[str, dict]:
    """Photograph the sites that are missing or old. Returns what is known of each one that has a picture."""
    folder().mkdir(parents=True, exist_ok=True)
    index, now = _index(), time.time()

    def fresh(site: dict) -> bool:
        known = index.get(site["id"])
        if not known or known.get("url") != site["url"]:
            return False
        days = RETRY_DAYS if known.get("error") else KEEP_DAYS
        return now - known["at"] < days * 86400 and (bool(known.get("error")) or image(site["id"]) is not None)

    missing = [{"id": s["id"], "url": s["url"]} for s in sites if not fresh(s)]
    if missing:
        urls = {s["id"]: s["url"] for s in missing}
        for r in _node("capture", {"sites": missing, "out": str(folder()), "limitMs": limit_s * 1000}, limit_s + 60):
            old = index.get(r["id"])
            if r.get("error") and old and not old.get("error") and old.get("url") == urls[r["id"]]:
                continue  # A bad day of the site: the old picture is still good.
            index[r["id"]] = {"url": urls[r["id"]], "at": now, **{k: r[k] for k in ("facts", "error") if r.get(k)}}
        io.write_json(folder() / "index.json", index)
    return {s["id"]: index[s["id"]] for s in sites if s["id"] in index and not index[s["id"]].get("error") and image(s["id"])}


def _pictures(workspace: Path) -> list[Path]:
    """What is in design/references/, without links to pictures that are not of the project."""
    return sorted(f for f in (workspace / "design" / "references").glob("*") if f.suffix.lower() in IMAGES and io.inside(workspace, f))


def given(workspace: Path, goal: str) -> tuple[list[dict], list[Path]]:
    """What the person pointed at: addresses in the goal and images in design/references/."""
    sites = []
    for url in dict.fromkeys(u.rstrip(".,;:") for u in URL.findall(goal)):
        name = re.sub(r"^www\.|\.\w+$", "", url.split("/")[2].split(":")[0])
        sites.append({"id": f"yours-{io.slugify(name)}", "url": url, "tags": "given by the person", "learn": "The person named this site"})
    files = _pictures(workspace)
    return sites[:4], files[:5]


def adopt(files: list[Path]) -> list[dict]:
    """Keep the person's own images next to the photographs, so that both are used the same way."""
    out = []
    for file in files:
        site_id = f"yours-{io.slugify(file.stem)}"
        out.append({"id": site_id, "image": str(file), "learn": f"The person's own reference ({file.name})"})
    return out


def sheets(items: list[dict], out: Path) -> list[Path]:
    """Contact sheets of nine, labelled with the id of each site. items: id and image."""
    groups = [items[n:n + PER_SHEET] for n in range(0, len(items), PER_SHEET)]
    out.mkdir(parents=True, exist_ok=True)
    plan = [{"file": str(out / f"{out.name}-{n}.jpg"), "items": [{"id": i["id"], "label": i["id"], "image": i["image"]} for i in g]}
            for n, g in enumerate(groups, 1)]
    if plan:
        _node("sheets", {"sheets": plan, "out": str(folder())}, 60)
    return [Path(p["file"]) for p in plan if Path(p["file"]).is_file()]


def lend(ids: list[str], workspace: Path) -> list[str]:
    """Copy pictures into the ignored .flock folder of a worktree: agents may only open files of their own folder."""
    lent = []
    for site_id in ids:
        source = image(site_id) or next((f for f in _pictures(workspace) if f"yours-{io.slugify(f.stem)}" == site_id), None)
        if source:
            target = io.place(workspace, Path(paths.STATE_DIR, "design", f"{site_id}{source.suffix.lower()}"))
            shutil.copyfile(source, target)
            lent.append(target.relative_to(workspace).as_posix())
    return lent
