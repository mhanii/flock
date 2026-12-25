"""Two directions as moving sketches, so that the person chooses by seeing and not by reading."""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
import re
import shutil

from flock.common import io, paths, proc

import install
import palette as colors

LENT = f"{paths.STATE_DIR}/design/prototype.html"
# A model wrote these pages and the person opens them: they may draw and load fonts, and nothing else.
POLICY = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; img-src data: blob:; "
          "style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com data:\">")


def pick(answer: dict, tokens) -> list[int]:
    """The recommended option and, of the others, the one whose colors are furthest from it."""
    best = answer["recommended"]

    def world(n: int) -> list[int]:
        pal = tokens(answer["options"][n - 1]["palette"])
        return [*colors.rgb(pal["--bg"]), *colors.rgb(pal["--accent"])]
    others = [n for n in range(1, len(answer["options"]) + 1) if n != best]
    return [best, max(others, key=lambda n: sum(abs(a - b) for a, b in zip(world(n), world(best))))]


def _page(html: str) -> str | None:
    """The document with its policy, or None if it is not one."""
    head = re.search(r"(?i)<head[^>]*>", html)
    if not head or "</html>" not in html.lower():
        return None
    return html[:head.end()] + POLICY + html[head.end():]


def show(answer: dict, folder: Path) -> str:
    """Check the sketches in a browser and leave a page to compare the good ones. Returns what to tell the person, or nothing."""
    files = {}
    for saved in sorted(folder.glob("[0-9].json")):
        page = _page((io.read_json(saved, {}) or {}).get("html") or "")
        if page:
            files[int(saved.stem)] = file = saved.with_suffix(".html")
            file.write_text(page, encoding="utf-8")
    modules = install.node_home() / "node_modules"
    if not files or not install.ready(modules):
        return ""
    done = proc.run(["node", str(Path(__file__).with_name("prototype.cjs")), *map(str, files.values())], cwd=folder, timeout=150, env=install.node_env(modules))
    seen = {s["file"]: s for s in (io.find_json_object(done.output) or {}).get("sketches", [])} if done.code == 0 else {}
    good = [n for n, f in files.items() if (s := seen.get(str(f))) and s["moved"] and not s["errors"]]
    for n in set(files) - set(good):
        files[n].unlink()
    if not good:
        return ""
    good.sort(key=lambda n: n != answer["recommended"])
    index = folder / "index.html"
    index.write_text(_viewer([(n, answer["options"][n - 1]) for n in good]), encoding="utf-8")
    names = " y ".join(str(n) for n in good)
    return (f"Mira en movimiento {'las direcciones' if len(good) > 1 else 'la dirección'} {names} antes de elegir. Abre en el navegador:\n{index.as_uri()}\n"
            "Son bocetos de la primera pantalla, no la web terminada.")


def _viewer(options: list[tuple[int, dict]]) -> str:
    tabs = "".join(f'<button type="button" data-n="{n}" aria-pressed="false"><b>{n}</b> {escape(o["name"])}</button>' for n, o in options)
    ideas = "".join(f'<p data-n="{n}" hidden>{escape(io.clip(o["idea"], 320))}</p>' for n, o in options)
    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Elige una dirección</title><style>
*{{box-sizing:border-box}}body{{margin:0;height:100dvh;display:grid;grid-template-rows:auto 1fr;font:15px/1.45 system-ui,sans-serif;background:#1b1b1d;color:#f2f2f2}}
header{{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;padding:10px 16px}}nav{{display:flex;flex-wrap:wrap;gap:8px}}
button{{font:inherit;min-height:44px;padding:0 16px;color:inherit;background:#2c2c30;border:1px solid #55555c;border-radius:6px;cursor:pointer}}
button[aria-pressed=true]{{background:#f2f2f2;color:#1b1b1d}}button:focus-visible{{outline:3px solid #8ab4ff;outline-offset:2px}}p{{margin:0;flex:1 1 320px;color:#cfcfd4}}iframe{{width:100%;height:100%;border:0;background:#fff}}
</style></head><body><header><nav aria-label="Direcciones">{tabs}</nav>{ideas}<button type="button" id="again">Repetir</button></header>
<iframe title="Boceto" sandbox="allow-scripts"></iframe><script>
const frame = document.querySelector("iframe"), tabs = [...document.querySelectorAll("nav button")];
const show = n => {{ frame.src = n + ".html"; for (const t of tabs) t.setAttribute("aria-pressed", t.dataset.n === n); for (const p of document.querySelectorAll("p")) p.hidden = p.dataset.n !== n; }};
for (const t of tabs) t.addEventListener("click", () => show(t.dataset.n));
document.getElementById("again").addEventListener("click", () => show(tabs.find(t => t.getAttribute("aria-pressed") === "true").dataset.n));
show(tabs[0].dataset.n);
</script></body></html>
"""


def _kept(design: str) -> Path:
    return paths.user_home() / "prototypes" / f"{hashlib.sha256(design.encode()).hexdigest()[:16]}.html"


def keep(folder: Path | None, choice: int, design: str) -> None:
    """Remember the sketch the person chose, next to the design it belongs to."""
    if folder and (source := folder / f"{choice}.html").is_file():
        target = _kept(design)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def lend(workspace: Path, design: str) -> str:
    """Leave the chosen sketch where the author of the page can open it, and say what it is for."""
    source = _kept(design)
    if not source.is_file():
        return ""
    target = workspace / LENT
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return (f"The person chose this design after seeing `{LENT}` move. Open it first and keep its look and the feel of its motion. "
            "It is a sketch: build the real page properly, and follow DESIGN.md where they differ.")
