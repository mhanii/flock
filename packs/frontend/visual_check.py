"""Open the UI in a real browser on desktop and mobile, and report what a user would see broken."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import urlopen

from flock.common import gate, proc
from flock.common.io import inside, read_json, write_json

import install
import references

GATE = "frontend:visual_check"
START_TIMEOUT = 90
BROWSER_TIMEOUT = 540
MOTION_TIMEOUT = 300
SHIFT = 0.1  # Of the screen, as browsers measure it. More than this is what Google calls "needs improvement".
USED = 0.7  # Of a 1920 px screen, from the leftmost to the rightmost thing of the page.
FIXES = {
    "horizontal_overflow": "Let the element shrink or wrap: min-width: 0, max-width: 100%, flex-wrap, or scroll inside its own container.",
    "runtime_error": "Fix the error in the page or the missing file.",
    "broken_image": "Fix the path or add the file.",
    "missing_viewport": 'Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
    "missing_font": "Load the fonts named in DESIGN.md.",
    "touch_target": "Give it at least 44x44px on mobile, with padding or min-height.",
    "clipped_text": "Let the text wrap or give it more room.",
    "overlap": "Separate the controls.",
    "layout_shift": "Reserve the room before it arrives: width and height or aspect-ratio on images and embeds, a fallback font with similar metrics, a fixed place for "
                    "banners and for data that loads later.",
    "no_motion": "Build the motion that DESIGN.md describes, and put data-testid=\"demo-start\" on the control that starts it.",
    "motion.missing": "Build it, with data-motion=\"<id>\" on what moves and data-motion-trigger=\"<id>\" on what starts it.",
    "motion.covers_content": "End the movement in a place kept empty for it, or let the element leave. Check desktop and mobile.",
    "motion.jump": "Start from where the element is and end where it stays: same start and end values as the resting styles, no swap of position at the end.",
    "motion.duration": "Match the time in DESIGN.md, counting delays and the last element of the group.",
    "motion.interrupt": "Animate from the current state to an absolute target, cancel the previous run first, or ignore the trigger while it runs.",
    "motion.reduced": "With prefers-reduced-motion, show the same end state without the travel; a short fade is enough.",
    "motion.offscreen": "Stop the loop with an IntersectionObserver and when document.hidden is true.",
    "motion.jank": "Do less in each frame: no layout reads or React renders per frame, smaller canvas, fewer blurs.",
    "motion.error": "Fix the error in the page.",
    "motion.slow_without_gpu": "Never at the cost of sharpness: words, lines and points keep the resolution of the screen. Compute the field at a fraction of the screen (a third is enough without a GPU) and scale it up, with the main line and the points drawn "
                                "sharp on top. Lower and raise that fraction all the time from the measured frame time, not once.",
    "motion.extra_loops": "Keep one handle: cancelAnimationFrame before asking for a new loop, or never stop asking and skip the work while the tab is hidden.",
    "motion.reduced_dead": "With prefers-reduced-motion stop only what moves by itself. Keep the loop running and let the pointer still change the drawing.",
    "motion.no_reaction": "Let the pointer enter the formula of what is drawn, listening on window, so that it changes shape near it. Make the change big enough to notice.",
    "motion.unsure": "Move the pointer over it and check that something near it changes within 100 ms.",
    "lost_title": "Whatever hides the title during the jump must give it back when it ends, also when the jump is interrupted or starts from another section.",
    "empty_start": "Any sign of a visitor starts the entrance: moving the pointer, scrolling, a key or a touch. And the first screen leaves with the scroll: it goes out little by little, and not before half of it has left.",
    "duplicate_link": "Keep one, where people look for it, and remove the other.",
    "narrow_page": "Let the layout breathe with the screen: a fluid container and margins, with only the running text limited in width.",
}


class Skip(Exception):
    """The check cannot run here, and that is not the task's fault."""


class ServerError(Exception):
    pass


def motion_dial(design: Path | None) -> int:
    """How much motion DESIGN.md promises, from 0 to 10."""
    found = re.search(r"(?m)^Dials:.*motion=(\d+)", design.read_text(encoding="utf-8", errors="replace")) if design else None
    return int(found.group(1)) if found else 0


def beats(design: Path | None) -> list[dict]:
    """The animations DESIGN.md promises, by id. A design without them is watched on load and on its main button."""
    text = design.read_text(encoding="utf-8", errors="replace") if design else ""
    found = [{"id": m[1], "trigger": m[2], "duration_ms": int(m[3])} for m in re.finditer(
        r"(?m)^- Motion `([\w-]+)` \((load|click|hover|scroll|drag|pointer), (\d+) ms\)", text)]
    return found or ([{"id": None, "trigger": t} for t in ("load", "click")] if motion_dial(design) >= 4 else [])


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _is_static(index: Path) -> bool:
    """False for an index.html that a bundler has to process first."""
    text = index.read_text(encoding="utf-8", errors="replace")
    return not re.search(r"""src=["'][^"']*\.(tsx?|jsx)["']|src=["']/?src/|%PUBLIC_URL%|%sveltekit""", text)


def plan_server(workspace: Path, task: dict, port: int) -> tuple[list[str], str, list[str], Path]:
    """Command, base URL, routes and working directory of the server to check."""
    preview = task.get("preview") or {}
    routes = [r if r.startswith("/") else f"/{r}" for r in preview.get("routes") or []] or ["/"]
    if preview.get("command"):
        argv = [str(a).replace("{port}", str(port)) for a in preview["command"]]
        url = str(preview.get("url") or "http://127.0.0.1:{port}").replace("{port}", str(port))
        return argv, url, routes, workspace
    package = read_json(workspace / "package.json", {})
    scripts = package.get("scripts") or {}
    for folder in (workspace, workspace / "public", workspace / "dist"):
        index = folder / "index.html"
        if index.is_file() and (_is_static(index) or not scripts):
            argv = [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1", "--directory", str(folder)]
            return argv, f"http://127.0.0.1:{port}", routes, workspace
    built = any((workspace / d).is_dir() for d in ("dist", "build", ".next", ".output", ".svelte-kit"))
    name = next((s for s in (["preview"] if built else []) + ["dev", "start", "preview"] if s in scripts), None)
    if name is None:
        raise Skip("Nothing to open: the task has no preview, and there is no index.html or package.json dev script")
    if (package.get("dependencies") or package.get("devDependencies")) and not (workspace / "node_modules").is_dir():
        raise Skip("The project's dependencies are not installed (node_modules is missing)")
    return ["npm", "run", name, "--", "--port", str(port)], f"http://localhost:{port}", routes, workspace


def wait_ready(child: proc.Child, url: str) -> str:
    """The URL that answers. Some servers listen only on IPv6 localhost, so both names are tried."""
    candidates = [url] + ([url.replace("127.0.0.1", "localhost")] if "127.0.0.1" in url else [])
    deadline, failing = time.monotonic() + START_TIMEOUT, None
    while time.monotonic() < deadline:
        for candidate in candidates:
            try:
                with urlopen(candidate, timeout=5):
                    return candidate
            except HTTPError as exc:
                if exc.code < 500:
                    return candidate
                failing = candidate  # Up, but maybe still compiling.
            except (OSError, ValueError):
                pass
        if child.popen.poll():
            raise ServerError(f"The server stopped with code {child.popen.returncode}")
        time.sleep(0.25)
    if failing:
        return failing
    raise ServerError(f"The server did not answer at {url} in {START_TIMEOUT}s. It must listen on the port in {{port}} or PORT")


def find_modules(workspace: Path) -> Path:
    for modules in (install.node_home() / "node_modules", workspace / "node_modules"):
        if install.ready(modules):
            return modules
    raise Skip("The browser is not installed. Install it with: flk pack install frontend")


def ambition(design: Path | None) -> str:
    found = re.search(r"(?m)^Ambition: *(\w+)", design.read_text(encoding="utf-8", errors="replace")) if design else None
    return found.group(1) if found else ""


def behind(design: Path | None) -> bool:
    """Whether the idea of this design lives behind the page."""
    return bool(design and re.search(r"(?m)^Stage: *background", design.read_text(encoding="utf-8", errors="replace")))


def measured(film: dict) -> str:
    """What Flock saw with its own eyes, for the person. An author's figures are not evidence."""
    parts = [f"{film['plain']} fps sin tarjeta gráfica, en una pantalla de 1920 px"] if film.get("plain") else []
    parts += [f"la entrada dura {b['ms'] / 1000:.1f} s".replace(".", ",") for b in film.get("beats", []) if b["trigger"] == "load" and b.get("ms")][:1]
    return "; ".join(parts)


def prioritize(checks: list[dict], showcase: bool = False) -> list[dict]:
    """Merge the findings of every page into one list, worst first and without repeats."""
    merged: dict[tuple, dict] = {}

    def add(severity: str, category: str, check: dict, detail: str) -> None:
        item = merged.setdefault((severity, category, check["route"], detail), {
            "severity": severity, "category": category, "route": check["route"], "devices": [], "detail": detail})
        if check["device"] not in item["devices"]:
            item["devices"].append(check["device"])

    for check in checks:
        for error in check["errors"]:
            add(error["severity"], "runtime_error", check, error["message"])
        if check["over"]:
            add("P0", "horizontal_overflow", check, f"The page can be dragged {check['over']}px sideways because of {', '.join(check['overflow'][:3])}")
        if check["brokenImages"]:
            add("P0", "broken_image", check, f"Images that do not load: {', '.join(check['brokenImages'][:4])}")
        if check["missingViewport"]:
            add("P0", "missing_viewport", check, "No viewport meta tag, so phones show a tiny desktop page")
        for violation in check["axe"]:
            severity = "P0" if violation["impact"] in ("critical", "serious") else "P1"
            where = ", ".join(violation["selectors"][:3])
            add(severity, f"axe:{violation['id']}", check, f"{violation['help']} ({violation['count']}): {where}")
        for slop in check["domSlop"]:
            add(slop["severity"], f"dom_slop:{slop['id']}", check, slop["detail"])
        if check["missingFonts"]:
            add("P1", "missing_font", check, f"Fonts not loaded: {', '.join(check['missingFonts'])}")
        for category, key in (("clipped_text", "clipped"), ("overlap", "overlaps"), ("touch_target", "touchTargets")):
            if check[key]:
                add("P1", category, check, f"{len(check[key])}: {', '.join(check[key][:4])}")
        shift = check.get("shift") or {}
        if shift.get("score", 0) > SHIFT:
            add("P1", "layout_shift", check, f"On a slow connection the page jumps while it loads: {', '.join(shift['moved']) or 'an element that is gone'}")
        space = check.get("space") or {}
        if space.get("duplicates"):
            add("P0" if showcase else "P1", "duplicate_link", check, f"The same link twice on one screen: {', '.join(space['duplicates'])}")
        if check is checks[0] and space.get("used", 1) < USED:
            add("P0" if showcase else "P1", "narrow_page", check, f"On a 1920 px screen everything stays inside {round(100 * space['used'])}% of the width, between two empty margins")
    return sorted(merged.values(), key=lambda i: i["severity"])


def motion_failures(film: dict, dial: int, route: str) -> list[dict]:
    """What the capture of the animations measured, in the same shape as the rest."""
    merged: dict[tuple, dict] = {}
    seen = film.get("beats", [])
    # The signature comes first in DESIGN.md. A minor beat may be dropped: better than correcting it three times.
    lead = {b["id"] for n, b in enumerate(seen) if n == 0 or b["trigger"] in ("pointer", "scroll")}
    for i in film.get("issues", []):
        minor = i["rule"] == "motion.missing" and seen and i["beat"] not in lead
        item = merged.setdefault((i["rule"], i["beat"], i["message"]), {
            "severity": "P1" if minor else i["severity"], "category": i["rule"], "route": route, "devices": [], "detail": f"{i['beat']}: {i['message']}"})
        item["devices"].append(i["device"])
    if seen and dial >= 6 and not any(b["id"] or b["moved"] for b in seen):
        merged["still"] = {"severity": "P0" if dial >= 7 else "P1", "category": "no_motion", "route": route, "devices": ["desktop"],
                           "detail": "DESIGN.md promises motion, but nothing moves on load or with the main button"}
    return list(merged.values())


def evidence(checks: list[dict], strips: list[str], out: Path) -> list[str]:
    """Up to ten pictures of the pages (first viewports, full pages and states) and then every animation. Each has its own reviewer."""
    shots = []
    for order, check in enumerate(checks):
        shots += [(rank, order, name) for rank, name in ((0, check["screenshot"]), (1, check.get("wide")), (1, check["fullPage"])) if name]
        shots += [(2, order, name) for name in check["states"]]
    # The main page whole before the first screen of the tenth route.
    pages = [name for rank, order, name in sorted(shots, key=lambda s: (s[1] > 1, s[0], s[1])) if (out / name).is_file()][:10]
    films = [name for name in sorted(strips, key=lambda s: "_mobile_" in s) if (out / name).is_file()]
    return [str((out / name).resolve()) for name in pages + films]


def fresh_evidence(checks: list[dict], strips: list[str], design: Path, out: Path) -> list[str]:
    """What somebody who has not read DESIGN.md gets: the main page, how it moves, and sites that people admire to compare it with."""
    for old in out.glob("fresh_*"):
        old.unlink()
    named = re.search(r"(?m)^References: *(.+)$", design.read_text(encoding="utf-8", errors="replace"))
    ids = [r.strip() for r in named.group(1).split(",")] if named else []
    rivals = [f for f in map(references.image, dict.fromkeys(ids + [s["id"] for s in references.library()])) if f][:3]
    own = [checks[0]["screenshot"], checks[0].get("wide"), checks[0]["fullPage"], checks[1]["screenshot"] if len(checks) > 1 else None,
           *[c["screenshot"] for c in checks[2::2]][:3], *[s for s in strips if "_mobile_" not in s][:2], *[n for n in read_json(out / "walk.json", []) or [] if n.startswith("walk_")]]
    copies = [(out / name, f"fresh_{n}_{Path(name).stem}{Path(name).suffix}") for n, name in enumerate(own, 1) if name and (out / name).is_file()]
    copies += [(file, f"fresh_admired_{n}{file.suffix}") for n, file in enumerate(rivals, 1)]
    return [shutil.copyfile(source, out / name) and str((out / name).resolve()) for source, name in copies]


def browse(workspace: Path, task: dict, out: Path, design: Path | None, **options) -> tuple[proc.Done, list[str]]:
    """Start the server, run the browser scripts against it, and stop everything."""
    modules = find_modules(workspace)
    port = free_port()
    argv, url, routes, cwd = plan_server(workspace, task, port)
    log_path = out / "server.log"
    env = proc.clean_env({"PORT": str(port), "BROWSER": "none"})
    with log_path.open("wb") as log:
        try:
            child = proc.Child(proc.resolve(argv, env, cwd), cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        except OSError as exc:
            raise ServerError(f"Could not run {argv[0]}: {exc}") from exc
        try:
            base = wait_ready(child, url)
            write_json(out / "config.json", {"base": base, "routes": routes, "out": str(out), "design": str(design or ""),
                                              "moving": motion_dial(design) >= 4,
                                              **options})
            done = proc.run(["node", str(Path(__file__).with_name("visual_check.cjs")), str(out / "config.json")],
                            cwd=out, timeout=BROWSER_TIMEOUT, env=install.node_env(modules))
            if not done.code and not options.get("quick") and (wanted := beats(design)):
                # After the rest and not at the same time: smoothness is measured on a quiet computer.
                write_json(out / "motion_config.json", {"url": base.rstrip("/") + routes[0], "out": str(out), "beats": wanted})
                film = proc.run(["node", str(Path(__file__).with_name("motion_capture.cjs")), str(out / "motion_config.json")],
                                cwd=out, timeout=MOTION_TIMEOUT, env=install.node_env(modules))
                if film.code:
                    write_json(out / "motion.json", {"error": film.output[-400:].strip()})
            if not done.code and not options.get("quick") and ambition(design) in ("showcase", "product"):
                write_json(out / "walk_config.json", {"url": base.rstrip("/") + routes[0], "out": str(out), "bare": behind(design)})
                proc.run(["node", str(Path(__file__).with_name("walk.cjs")), str(out / "walk_config.json")], cwd=out, timeout=120, env=install.node_env(modules))
        finally:
            child.kill()
            child.close()
    return done, routes


def run(workspace: Path, task: dict, out: Path, design: Path | None) -> dict:
    done, routes = browse(workspace, task, out, design)
    checks = read_json(out / "checks.json")
    if done.code or not checks:
        raise RuntimeError(f"The browser check failed: {done.output[-800:].strip()}")
    film = read_json(out / "motion.json", {})
    failures = sorted(prioritize(checks, ambition(design) == "showcase") + motion_failures(film, motion_dial(design), routes[0]), key=lambda i: i["severity"])
    report = out / "visual_report.json"
    write_json(report, {"prioritizedFailures": failures, "checks": checks, "motion": film})
    issues = []
    for item in failures:
        fix = FIXES.get(item["category"]) or ("See https://dequeuniversity.com/rules/axe/4.10/" + item["category"][4:]
                                              if item["category"].startswith("axe:") else None)
        issues.append(gate.issue(item["category"], f"{item['route']} ({', '.join(item['devices'])}): {item['detail']}",
                                 severity=item["severity"], fix_hint=fix))
    issues += [gate.issue(f["rule"], f["message"], severity=f["severity"], fix_hint=FIXES.get(f["rule"])) for f in read_json(out / "walk_faults.json", []) or []]
    blocking = sum(i["severity"] == "P0" for i in issues)
    summary = f"{len(routes)} routes on desktop, mobile and a large screen, {blocking} blocking, {len(issues) - blocking} advisory"
    if film.get("error"):
        summary += f". The animations could not be captured, so nobody has checked them: {film['error'][-200:]}"
    elif film and not film["gpu"]:
        summary += ". No free GPU here: smoothness was not judged"
    pictures = evidence(checks, film.get("strips", []), out)
    if design and ambition(design) in ("showcase", "product"):
        pictures += [str((out / n).resolve()) for n in read_json(out / "walk.json", []) or [] if n.startswith("bare_")]
        pictures += fresh_evidence(checks, film.get("strips", []), design, out)
    return gate.result(GATE, "FAIL" if blocking else "PASS", summary, issues=issues, evidence=pictures, log_path=str(report))


def main() -> int:
    start = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--task-file", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--design", type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    for old in ("checks.json", "motion.json", "walk.json", "walk_faults.json"):
        (out / old).unlink(missing_ok=True)
    task = (read_json(args.task_file, {}) if args.task_file else {}) or {}
    design = args.design.resolve() if args.design and args.design.is_file() and inside(args.workspace, args.design) else None
    try:
        res = run(args.workspace.resolve(), task, out, design)
    except Skip as exc:
        res = gate.result(GATE, "SKIPPED", skip_reason=str(exc))
    except ServerError as exc:
        log = out / "server.log"
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]) if log.is_file() else ""
        res = gate.result(GATE, "FAIL", f"{exc}\n{tail}".strip()[-3500:], log_path=str(log), issues=[
            gate.issue("server_start", str(exc), fix_hint="Check the preview command and the log in the summary.")])
    except (RuntimeError, OSError) as exc:
        res = gate.result(GATE, "ESCALATE", str(exc))
    res["duration_s"] = round(time.monotonic() - start, 3)
    return gate.emit(res)


if __name__ == "__main__":
    raise SystemExit(main())
