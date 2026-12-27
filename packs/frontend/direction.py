"""The design direction of a project: the assignment for the director, the check of its answer, and DESIGN.md."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

from flock.common import gate, io, schema

import context
import design_selector as selector
import palette as colors
import references
import skills
import taste
import visual_check

PACK = Path(__file__).resolve().parent
PICTURES = ".flock/check"
CHOSEN = context.CHOSEN
SCHEMA = Path(__file__).with_name("direction.schema.json")
RECENT = 6
# What the person says when they want something alive, and what each option must then have.
ALIVE = {"pointer": re.compile(r"\b(rat[oó]n|mouse|cursor|puntero|pointer)\b", re.I), "scroll": re.compile(r"\bscroll\w*", re.I)}
BEHIND = re.compile(r"\b(de fondo|(?:el|al|del|como) fondo|background)\b", re.I)
# The color of the ground, or what they do not want, asks for neither.
_TONE = r"(?:blanc[oa]|negr[oa]|clar[oa]|oscur[oa]|gris|crema|beige|azul|verde|roj[oa]|amarill[oa]|naranja|ros[ao]|morad[oa]|lis[oa]|plan[oa]|white|black|light|dark|gr[ae]y|cream|blue|green|red|yellow|plain|solid)"
NOT_ALIVE = re.compile(rf"\b(?:colou?r|m[uú]sica|sonido|tono)s? (?:de|del) fondo\b|\bfondo (?:\w+ ){{0,2}}?{_TONE}\b|\b{_TONE} background\b|\bbackground (?:colou?r|music|sound)s?\b"
                       r"|\b(?:sin|no|nada de|without)\b[^.,;]{0,30}?\b(?:scroll\w*|rat[oó]n|mouse|cursor|puntero|pointer)", re.I)
AMBITION = {"utility": "utilidad", "product": "producto", "showcase": "escaparate"}


# ------------------------------------------------------------------ the assignment
def _history(file: Path) -> list[dict]:
    saved = io.read_json(file, [])
    return [e for e in saved if isinstance(e, dict)][-RECENT:] if isinstance(saved, list) else []


def brief(workspace: Path, goal: str, history_file: Path, out: Path, *, pictures: bool = True) -> dict | None:
    """Text and images for the director, or None when the project already has its design."""
    if (workspace / "DESIGN.md").exists():
        return None
    out.mkdir(parents=True, exist_ok=True)
    sites, files = references.given(workspace, goal)
    library = references.library()
    known = references.ensure(sites + library) if pictures else {}
    mine = references.adopt(files) + [
        {"id": s["id"], "image": str(references.image(s["id"])), "learn": s["learn"], **known[s["id"]]} for s in sites if s["id"] in known]
    shelf = [{**s, "image": str(references.image(s["id"])), **known[s["id"]]} for s in library if s["id"] in known]
    images = (references.sheets(mine, out / "yours") if mine else []) + (references.sheets(shelf, out / "library") if shelf else [])
    composed, layouts = taste.propose(goal, out) if pictures else ([], [])
    images = [*images[:1], *layouts, *images[1:]] if mine else [*layouts, *images]
    lines = []
    if composed:
        lines += ["Finished compositions from Taste Skill, for `composition_id`. The sheets named compositions show some of them on desktop and phone, "
                  "with sample words and the type fitted to each; grey is where the picture goes. Any id of the list can be used:"]
        lines += [f"- {c}" for c in composed] + [""]
    if mine:
        lines += ["References given by the person. They count more than the rest:"]
        lines += [f"- {m['id']}: {m['learn']}" + (f" ({m['facts']})" if m.get("facts") else "") for m in mine] + [""]
    lines += ["The project already uses React." if skills.uses_react(workspace) else "The project does not use React yet.", ""]
    lines += ["Real sites" + (" in the contact sheets, by id:" if shelf else " (no pictures here: use what you know of them), by id:")]
    lines += [f"- {s['id']} [{s['tags']}]: {s['learn']}" for s in (shelf or library)]
    if recent := _history(history_file):
        lines += ["", "This person's latest projects. Do not repeat their type or color world:"]
        lines += [f"- {e['name']}: {e['font']}, accent {e['accent']} on {e['bg']}" for e in recent]
    return {"text": "\n".join(lines), "images": [str(i) for i in images]}


# ------------------------------------------------------------------ checking the answer
def _google(font: str) -> str | None:
    """The css2 parameter of a font with the weights it really has, '' if it does not exist, None without network."""
    for axis in (":wght@400;500;600;700;800", ":wght@400;500;600;700", ":wght@400;700", ""):
        url = f"https://fonts.googleapis.com/css2?family={quote_plus(font)}{axis}"
        try:
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=8):
                return quote_plus(font) + axis
        except HTTPError as exc:
            if exc.code not in (400, 404):
                return None
        except (URLError, OSError):
            return None
    return ""


def _known_offline(font: str) -> bool:
    return any(font in (r["Heading Font"].strip(), r["Body Font"].strip()) for r in selector._table("typography"))


def _fonts(option: dict) -> list[str]:
    kind = option["type"]
    return list(dict.fromkeys(f.strip() for f in (kind["display_font"], kind["body_font"], kind["mono_font"]) if f and f.strip()))


def tokens(pal: dict) -> dict[str, str]:
    """The palette as CSS variables, with every text moved to a readable tone if it was not."""
    t = {"--" + k.replace("_", "-"): str(v).strip().upper() for k, v in pal.items() if k != "extra"}
    if any(not colors.HEX.match(v) for v in t.values()):
        return t
    levels = [t["--bg"], t["--surface"], t["--surface-elevated"]]
    for name in ("--text-primary", "--text-secondary", "--success", "--warn", "--danger"):
        if any(colors.contrast(t[name], level) < 4.5 for level in levels):
            t[name] = colors.readable(t[name], levels, 4.5)
    if colors.contrast(t["--accent"], t["--bg"]) < 3:
        t["--accent"] = colors.readable(t["--accent"], [t["--bg"]], 3.0)
    if colors.contrast(t["--accent-fg"], t["--accent"]) < 4.5:
        t["--accent-fg"] = colors.ink_on(t["--accent"])
    return t


def _alike(a: dict, b: dict) -> bool:
    """Same display type, or the same color world: canvas and accent that nobody would tell apart."""
    if a["type"]["display_font"].strip().lower() == b["type"]["display_font"].strip().lower():
        return True
    x, y = tokens(a["palette"]), tokens(b["palette"])
    if not all(colors.HEX.match(t[k]) for t in (x, y) for k in ("--bg", "--accent")):
        return False

    def close(c: str, d: str, limit: int) -> bool:
        return sum(abs(p - q) for p, q in zip(colors.rgb(c), colors.rgb(d))) < limit
    return close(x["--bg"], y["--bg"], 40) and close(x["--accent"], y["--accent"], 90)


def problems(answer: dict, recent: list[dict] = (), lookup=_google, goal: str | None = None) -> list[str]:
    """What the director must correct, in its own terms. An empty list means the answer can be used."""
    out = schema.errors(answer, json.loads(SCHEMA.read_text(encoding="utf-8")))
    if out:
        return out[:12]
    asked = " ".join(answer["asked"]).lower()
    alive = ". ".join(NOT_ALIVE.sub(" ", a) for a in answer["asked"])
    kind, given, ideas = answer["subject"]["kind"], (answer["brand"]["given"] or "").strip(), answer["brand"]["suggestions"]
    titles = {o["name"].strip().lower() for o in answer["options"]}
    if given and goal is not None and given.lower() not in goal.lower():
        out.append(f"brand.given: the brief never says '{given}'. Use null and suggest names")
    if not given and kind in ("company", "product") and len(ideas) < 3:
        out.append("brand.suggestions: the brief gives no name, so suggest at least three")
    out += [f"brand.suggestions: '{i['name']}' is the title of an option, not a brand" for i in ideas if i["name"].strip().lower() in titles]
    if kind == "company":
        out += [f"option {n}: a company site needs at least six parts in `story`, eight if nobody asked for less" for n, o in enumerate(answer["options"], 1) if len(o["story"]) < 6]
    known = taste.ids()
    used = [o["composition_id"] for o in answer["options"] if o["composition_id"]]
    for n, o in enumerate(answer["options"], 1):
        if o["stage"] == "background" and o["composition_id"]:
            out.append(f"option {n}: a background has no box to fill, so composition_id must be null")
        if o["stage"] != "background" and known and o["composition_id"] not in known:
            out.append(f"option {n}: composition_id '{o['composition_id']}' is not in the list")
        elif o["composition_id"] and known and o["composition_id"] not in taste.ids(*taste.public(answer["format"])):
            out.append(f"option {n}: composition_id '{o['composition_id']}' is not one for the format '{answer['format']}'")
    if known:
        if len(set(used)) < len(used):
            out.append("two options use the same composition_id: choose clearly different ones")
    found: dict[str, str | None] = {}
    for n, option in enumerate(answer["options"], 1):
        pal = tokens(option["palette"])
        extra = [e["hex"] for e in option["palette"]["extra"] if not colors.HEX.match(e["hex"].strip())]
        bad = [f"palette: {e}" for e in colors.contrast_errors(pal)] + [f"palette.extra: {h} is not #RRGGBB" for h in extra]
        for font in _fonts(option):
            if font not in found:
                found[font] = lookup(font)
            if found[font] == "" or found[font] is None and not _known_offline(font):
                bad.append(f"the font '{font}' is not on Google Fonts under that name")
        display = option["type"]["display_font"].strip()
        if display.lower() in selector.GENERIC_FONTS and display.lower() not in asked:
            bad.append(f"'{display}' has no character as a display font")
        if any(display.lower() == e["font"].lower() for e in recent) and display.lower() not in asked:
            bad.append(f"'{display}' was the display font of a recent project of this person")
        if answer["ambition"] == "showcase" and not option["signature"]:
            bad.append("a showcase needs a signature moment")
        triggers = {m["trigger"] for m in option["motion"]}
        if answer["ambition"] == "showcase" and not triggers & {"pointer", "scroll", "drag"}:
            bad.append("nothing answers the visitor: a showcase needs a beat with the trigger pointer, scroll or drag")
        bad += [f"the person asked for something that answers the {t}: add a beat with that trigger" for t, said in ALIVE.items() if said.search(alive) and t not in triggers]
        if BEHIND.search(alive) and option["stage"] != "background":
            bad.append("the person asked for a background, so stage must be 'background'")
        ids = [io.slugify(m["id"], 32) for m in option["motion"]]
        if len(set(ids)) < len(ids):
            bad.append("two motion beats have the same id")
        bad += [f"motion '{m['id']}': {m['duration_ms']} ms is not a real duration" for m in option["motion"] if not 60 <= m["duration_ms"] <= 20000]
        out += [f"option {n}: {b}" for b in bad]
    for a, b in ((0, 1), (0, 2), (1, 2)):
        if _alike(answer["options"][a], answer["options"][b]):
            out.append(f"options {a + 1} and {b + 1} share their display font or color world: make them clearly different")
    return out[:20]  # It has one more try: what is left out here would end it.


def question(answer: dict) -> dict:
    """The three options for a person, in a few lines each."""
    subject, brand = answer["subject"], answer["brand"]
    lines = [f"Lo que he entendido: {io.clip(subject['what'], 220)}", f"Ofrece: {io.clip(subject['offer'], 200)}",
             f"Para: {io.clip(subject['audience'], 160)}", "", f"Tres direcciones visuales. Nivel: {AMBITION[answer['ambition']]}."]
    for n, o in enumerate(answer["options"], 1):
        pal = tokens(o["palette"])
        lines += ["", f"{n}. {o['name']}" + (" (recomendada)" if n == answer["recommended"] else ""), f"   {io.clip(o['idea'], 320)}",
                  f"   Por qué: {io.clip(o['why'], 200)}",
                  f"   Letra {' + '.join(_fonts(o))} · fondo {pal['--bg']} · acento {pal['--accent']} · inspirada en {', '.join(o['references'])}"]
    if not brand["given"] and brand["suggestions"]:
        lines += ["", "No me has dado el nombre. Sugerencias:"] + [f"- {i['name']}: {io.clip(i['why'], 120)}" for i in brand["suggestions"]]
        lines += ["", f"Responde con un número y el nombre, por ejemplo «{answer['recommended']}, nombre {brand['suggestions'][0]['name']}». "
                      "Puede ser otro. También puedes escribir qué cambiarías."]
    else:
        lines += ["", "Responde con un número, o escribe qué cambiarías."]
    return {"text": "\n".join(lines), "options": [f"{n}. {io.clip(o['name'], 40)}" for n, o in enumerate(answer["options"], 1)],
            "recommended": answer["recommended"]}


# ------------------------------------------------------------------ DESIGN.md
def _flat(text: str | None, limit: int) -> str:
    return io.clip(re.sub(r"\s+", " ", (text or "").replace("`", "'")).strip(), limit)


def _between(value, low, high):
    return max(low, min(high, value))


def brand_name(answer: dict, note: str = "") -> tuple[str, bool]:
    """The name to use, and whether the person chose it."""
    brand = answer["brand"]
    if brand["given"]:
        return brand["given"].strip(), True
    said = None if len(note) > 160 else re.search(r"(?i)\b(?:nombre|marca|ll[aá]m\w+|name|call it)\b[\s:=]*(?:es\s+|is\s+|ser[aá]\s+)?[«\"'“]?([^«»\"'“”,.;\n]{2,40})", note)
    if said:
        return said.group(1).strip(), True
    for idea in brand["suggestions"]:
        if re.search(rf"(?i)(?<!\w){re.escape(idea['name'].strip())}(?!\w)", note):
            return idea["name"].strip(), True
    return (brand["suggestions"][0]["name"].strip(), False) if brand["suggestions"] else ("", False)


def _about(answer: dict, note: str) -> list[str]:
    subject, (name, chosen) = answer["subject"], brand_name(answer, note)
    lines = [f"- This is: {_flat(subject['what'], 260)}", f"- It offers: {_flat(subject['offer'], 260)}", f"- For: {_flat(subject['audience'], 200)}",
             f"- Evidence: {_flat(subject['proof'], 320)}",
             *[f"- A visitor must understand ({n}): {_flat(u, 200)}" for n, u in enumerate(subject["understand"], 1)]]
    if name:
        lines.insert(0, f"- Brand name: `{name}`" + ("" if chosen else " (provisional: the person has not chosen it, so say it in your summary)"))
    else:
        lines.insert(0, "- Brand name: none. Do not invent one; use a plain descriptive title")
    return lines


def render(answer: dict, choice: int, lookup=_google, note: str = "") -> str:
    o = answer["options"][choice - 1]
    kind, shape, dials, pal = o["type"], o["shape"], {k: _between(v, 1, 10) for k, v in o["dials"].items()}, tokens(o["palette"])
    fonts = _fonts(o)
    families = [lookup(f) or f"{quote_plus(f)}" for f in fonts]
    display, body = kind["display_font"].strip(), kind["body_font"].strip()
    big, small = _between(kind["display_px"], 22, 200), _between(kind["display_mobile_px"], 22, 72)
    size = f"clamp({small}px, {big / 14.4:.1f}vw, {big}px)" if big > small else f"{big}px"
    space = "4, 8, 12, 16, 20, 24, 32" if dials["density"] >= 8 else "4, 8, 16, 24, 32, 48, 72, 112" if dials["density"] <= 3 \
        else "4, 8, 12, 16, 24, 32, 48, 64"
    extra = [(f"--{io.slugify(e['name'], 20)}", e["hex"].strip().upper(), _flat(e["use"], 110)) for e in o["palette"]["extra"]]
    extra = [e for e in dict((e[0], e) for e in extra).values() if e[0] not in pal]
    pairing = f"`{display}` (display and headings)" + (f" + `{body}` (body and UI)" if body != display else "")
    if kind["mono_font"]:
        pairing += f" + `{kind['mono_font'].strip()}` (figures and code)"
    lines = [
        f"Preset: {io.slugify(o['name'])}", "Source: director", f"Kind: {answer['subject']['kind']}", f"Ambition: {answer['ambition']}",
        f"Technique: {'css' if answer['ambition'] == 'utility' else ', '.join(dict.fromkeys(o['technique']))}", f"Format: {answer['format']}", f"Stage: {o['stage']}",
        *([f"Composition: {o['composition_id']}", f"Facts: {_flat(o['facts'], 300)}"] if o["composition_id"] else []),
        f"Opening: {json.dumps({**o['words'], 'brand': brand_name(answer, note)[0]}, ensure_ascii=False)}",
        f"Dials: variance={dials['variance']}/10 | motion={dials['motion']}/10 | density={dials['density']}/10",
        f"Recipes: {', '.join(dict.fromkeys([*(['living-background'] if o['stage'] == 'background' else []), *answer['recipes']]))}", f"References: {', '.join(o['references'])}", "",
        f"# Design Contract: {_flat(o['name'], 60)} (label of this look, not a brand)", "", "## 0. What this is",
        *_about(answer, note),
        f"- Visual idea: {_flat(o['idea'], 500)}", *([f"- The person added when choosing: {_flat(note, 12000)}"] if note.strip() else []), *[f"- The person asked for: {_flat(a, 1200)}" for a in answer["asked"]], "",
        selector.SECTIONS[0], f"- Font pairing: {pairing}",
        f"- Source: Google Fonts (https://fonts.googleapis.com/css2?{'&'.join('family=' + f for f in families)}&display=swap)",
        f"- Display / Page title: `{size} / {_between(kind['display_leading'], 0.8, 1.4):g}`, weight `{_between(kind['display_weight'], 100, 900)}`, "
        f"tracking `{_between(kind['display_tracking_em'], -0.08, 0.1):g}em`",
        f"- Section heading: `{_between(kind['heading_px'], 15, 64)}px / 1.2`, weight `{_between(kind['display_weight'], 400, 800)}`, tracking `-0.01em`",
        f"- Body copy: `{_between(kind['body_px'], 14, 21)}px / 1.55`, weight `400`, measure `<= 66ch`",
        "- UI label / Meta: `13px / 1.4`, weight `500`",
        f"- Numeric values: `{_between(kind['body_px'], 14, 21)}px / 1.4`, `font-variant-numeric: tabular-nums`", "",
        selector.SECTIONS[1], "```css", ":root {", *[f"  {t}: {pal[t]};" for t in selector.TOKENS], *[f"  {n}: {h};" for n, h, _ in extra], "}", "```",
        "- `--accent` marks the main action, the active state and the focus ring. Status colors only describe real states.",
        *[f"- `{n}`: {use}" for n, _, use in extra], "- No colors outside these tokens, except tints of them.", "",
        selector.SECTIONS[2], *[f"- Part {n}: {_flat(s, 260)}" for n, s in enumerate(o["story"], 1)], f"- Composition: {_flat(o['composition'], 900)}", f"- Spacing scale (4px base): `{space}`",
        f"- Border radius: `{_between(shape['control_px'], 0, 40)}px` controls, `{_between(shape['panel_px'], 0, 64)}px` panels",
        f"- Edges: {_flat(shape['edges'], 260)}", "",
        selector.SECTIONS[3], f"- Words: \"{_flat(o['words']['title'], 120)}\" · {_flat(o['words']['context'], 200)} · action \"{_flat(o['words']['action'], 40)}\"",
        f"- Desktop (`1440x900`): {_flat(o['first_view_desktop'], 800)}",
        f"- Mobile (`390x844`): {_flat(o['first_view_mobile'], 600)}", "", "## 5. Signature, Motion & Characters"]
    if o["signature"] and answer["ambition"] != "utility":
        lines.append(f"- Signature moment: {_flat(o['signature'], 1000)}")
    lines += [f"- Motion `{io.slugify(m['id'], 32)}` ({m['trigger']}, {m['duration_ms']} ms): {_flat(m['what'], 320)}" for m in o["motion"][:6]] or ["- Motion: only feedback on controls, `160ms`"]
    if o["characters"]:
        lines.append(f"- Characters: {_flat(o['characters'], 1100)}")
    lines += [f"- Avoid: {_flat(a, 200)}" for a in o["avoid"]]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ prototypes
def _piece(answer: dict, choice: int, out: Path, lookup, note: str = "", small: bool = False) -> dict:
    folder = (out / "prototypes" / f"{choice}-{io.slugify(answer['options'][choice - 1]['name'], 32)}").resolve()
    if not note:
        shutil.rmtree(folder, ignore_errors=True)  # From an earlier proposal of this same job.
    folder.mkdir(parents=True, exist_ok=True)
    ready = (folder / "index.html").is_file()
    if small and note and ready:  # Its design holds everything they said before and only changes with a request that is not small.
        _archive(folder)
        return {"choice": choice, "folder": str(folder), "prompt": (PACK / "small.md").read_text(encoding="utf-8") + "\n" + note, "open": "index.html", "aside": ASIDE}
    io.atomic_write_text(folder / "DESIGN.md", render(answer, choice, lookup, note))
    task = {"title": "Prototype of the page", "what": "The first screen and the passage to two more sections", "scope": ["index.html"]}
    parts = [(PACK / name).read_text(encoding="utf-8") for name in ("RULES.md", "prototype.md", "PAGE.md")] + [context.build(folder, task, prototype=True, told=bool(note and ready))]
    if note and ready:
        _archive(folder)
        parts.append((PACK / "refine.md").read_text(encoding="utf-8") + "\n" + note)
    return {"choice": choice, "folder": str(folder), "prompt": "\n\n".join(parts), "open": "index.html", "aside": ASIDE}


ASIDE = ("DESIGN.md", "versions")  # In the folder of a prototype, but not part of its page.


def _archive(folder: Path) -> None:
    """The person may prefer an earlier one, whole and ready to open. The same page is not kept twice in a row."""
    kept = folder / "versions"
    kept.mkdir(exist_ok=True)
    past = sorted((p for p in kept.iterdir() if p.stem.isdigit()), key=lambda p: int(p.stem))
    now = {name: (folder / name).read_bytes() for name in io.tree(folder, ASIDE)}
    if not past or not past[-1].is_dir() or {n: (past[-1] / n).read_bytes() for n in io.tree(past[-1])} != now:
        io.copy_tree(folder, kept / str(int(past[-1].stem) + 1 if past else 1), ASIDE)


def prototypes(answer: dict, out: Path, lookup=_google, choice: int = 0, note: str = "", small: bool = False) -> list[dict]:
    """The recommended option and the boldest of the others, each in a folder with its own DESIGN.md and what its author must read.
    With `choice`, only that one, to be improved with what the person said after trying it."""
    if choice:
        return [_piece(answer, choice, out, lookup, note, small)]
    if answer["ambition"] == "utility":
        return []
    first = answer["recommended"]
    bold = max((n for n in range(1, len(answer["options"]) + 1) if n != first), key=lambda n: sum(answer["options"][n - 1]["dials"][d] for d in ("variance", "motion")))
    return [_piece(answer, n, out, lookup) for n in (first, bold)]


def prototype_problems(folder: Path, ignored: frozenset[str] = frozenset(), views: list[str] = ()) -> list[str]:
    """What would spoil the choice: it does not open, it breaks, or it does not answer the visitor. Its pictures stay for the reviewers.
    `views`: the addresses of its versions, the main one first."""
    if not (folder / "index.html").is_file():
        return ["There is no index.html in this folder"]
    out = folder / PICTURES
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    try:
        result = gate.waive(visual_check.run(folder, {"preview": {"routes": list(views)[:4]}}, out, folder / "DESIGN.md"), ignored)
    except (visual_check.Skip, visual_check.ServerError, RuntimeError, OSError):
        return []  # Nobody could look at it here, and that is not its fault.
    return [f"{i['rule']}: {i['message']}" + (f" Fix: {i['fix_hint']}" if i.get("fix_hint") else "") for i in result["issues"] if i["severity"] == "P0"][:8]


def apply(workspace: Path, answer: dict, choice: int, history_file: Path, lookup=_google, note: str = "", prototype: str = "") -> str:
    chosen = answer["options"][choice - 1]
    if prototype and (Path(prototype) / "index.html").is_file():
        shutil.rmtree((workspace / CHOSEN).parent, ignore_errors=True)
        io.copy_tree(Path(prototype), (workspace / CHOSEN).parent, ASIDE)
    io.atomic_write_text(workspace / "DESIGN.md", render(answer, choice, lookup, note))
    pal, saved = tokens(chosen["palette"]), io.read_json(history_file, [])
    entry = {"name": chosen["name"], "font": chosen["type"]["display_font"].strip(), "accent": pal["--accent"], "bg": pal["--bg"]}
    io.write_json(history_file, ((saved if isinstance(saved, list) else []) + [entry])[-50:])
    return chosen["name"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("brief", "check", "prototype", "prototype_check", "apply"))
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--history-file", type=Path, required=True)
    parser.add_argument("--goal-file", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--variant", default="full")
    parser.add_argument("--answer", type=Path)
    parser.add_argument("--choice", type=int, default=0)
    parser.add_argument("--note-file", type=Path, help="What the person added to the choice, such as a name, or all that they have said since")
    parser.add_argument("--views", type=Path, help="JSON list with the addresses of its versions")
    parser.add_argument("--size", default="full", choices=("small", "full"))
    parser.add_argument("--ignore", default="", help="Rules that the person does not care about, with commas")
    parser.add_argument("--prototype", default="", help="Folder of the prototype that was chosen")
    args = parser.parse_args()
    note = args.note_file.read_text(encoding="utf-8") if args.note_file and args.note_file.is_file() else ""
    if args.step == "brief":
        result = brief(args.workspace, args.goal_file.read_text(encoding="utf-8"), args.history_file, args.out, pictures=args.variant != "light")
        print(json.dumps(result, ensure_ascii=False) if result else "")
        return 0
    if args.step == "prototype_check":
        wrong = prototype_problems(args.workspace, frozenset(args.ignore.split(",")), io.read_json(args.views, []) if args.views else [])
        film = io.read_json(args.workspace / PICTURES / "motion.json", {}) or {}
        print("\n".join(f"- {w}" for w in wrong) or visual_check.measured(film))
        return 1 if wrong else 0
    answer = io.read_json(args.answer)
    if args.step == "prototype":
        print(json.dumps({"pieces": prototypes(answer, args.out, choice=args.choice, note=note, small=args.size == "small") if args.variant != "light" else []}))
        return 0
    if args.step == "check":
        goal = args.goal_file.read_text(encoding="utf-8") if args.goal_file else None
        if wrong := problems(answer, _history(args.history_file), goal=goal and f"{goal}\n{note}"):
            print("\n".join(f"- {w}" for w in wrong))
            return 1
        print(json.dumps(question(answer), ensure_ascii=False))
        return 0
    print(apply(args.workspace, answer, args.choice or answer["recommended"], args.history_file, note=note, prototype=args.prototype))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
