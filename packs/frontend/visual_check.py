"""Open the UI in a real browser on desktop and mobile, and report what a user would see broken."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import urlopen

from flock.common import gate, proc
from flock.common.io import read_json, write_json

import install

GATE = "frontend:visual_check"
START_TIMEOUT = 90
BROWSER_TIMEOUT = 420
FIXES = {
    "horizontal_overflow": "Let the element shrink or wrap: min-width: 0, max-width: 100%, flex-wrap, or scroll inside its own container.",
    "runtime_error": "Fix the error in the page or the missing file.",
    "broken_image": "Fix the path or add the file.",
    "missing_viewport": 'Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
    "missing_font": "Load the fonts named in DESIGN.md.",
    "touch_target": "Give it at least 44x44px on mobile, with padding or min-height.",
    "clipped_text": "Let the text wrap or give it more room.",
    "overlap": "Separate the controls.",
    "no_motion": "Build the motion that DESIGN.md describes, and put data-testid=\"demo-start\" on the control that starts it.",
}


class Skip(Exception):
    """The check cannot run here, and that is not the task's fault."""


class ServerError(Exception):
    pass


def motion_dial(design: Path | None) -> int:
    """How much motion DESIGN.md promises, from 0 to 10."""
    found = re.search(r"(?m)^Dials:.*motion=(\d+)", design.read_text(encoding="utf-8", errors="replace")) if design else None
    return int(found.group(1)) if found else 0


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


def prioritize(checks: list[dict], motion: int = 0) -> list[dict]:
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
        if check["overflow"]:
            add("P0", "horizontal_overflow", check, f"The page is wider than the screen because of {', '.join(check['overflow'][:3])}")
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
        if check.get("still") and motion >= 6:
            add("P0" if motion >= 7 else "P1", "no_motion", check, "DESIGN.md promises motion, but nothing moved on screen in 9 seconds")
        for category, key in (("clipped_text", "clipped"), ("overlap", "overlaps"), ("touch_target", "touchTargets")):
            if check[key]:
                add("P1", category, check, f"{len(check[key])}: {', '.join(check[key][:4])}")
    return sorted(merged.values(), key=lambda i: i["severity"])


def evidence(checks: list[dict], out: Path) -> list[str]:
    """Up to six images: first viewports, the animation frame by frame, full pages and states."""
    shots = []
    for order, check in enumerate(checks):
        shots += [(rank, order, name) for rank, name in ((0, check["screenshot"]), (1, check.get("motion")), (2, check["fullPage"])) if name]
        shots += [(3, order, name) for name in check["states"]]
    return [str((out / name).resolve()) for _, _, name in sorted(shots) if (out / name).is_file()][:6]


def browse(workspace: Path, task: dict, out: Path, design: Path | None, **options) -> tuple[proc.Done, list[str]]:
    """Start the server, run the browser script against it, and stop everything."""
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
                                              "motion": motion_dial(design), **options})
            done = proc.run(["node", str(Path(__file__).with_name("visual_check.cjs")), str(out / "config.json")],
                            cwd=out, timeout=BROWSER_TIMEOUT, env=install.node_env(modules))
        finally:
            child.kill()
            child.close()
    return done, routes


def run(workspace: Path, task: dict, out: Path, design: Path | None) -> dict:
    done, routes = browse(workspace, task, out, design)
    checks = read_json(out / "checks.json")
    if done.code or not checks:
        raise RuntimeError(f"The browser check failed: {done.output[-800:].strip()}")
    failures = prioritize(checks, motion_dial(design))
    report = out / "visual_report.json"
    write_json(report, {"prioritizedFailures": failures, "checks": checks})
    issues = []
    for item in failures:
        fix = FIXES.get(item["category"]) or ("See https://dequeuniversity.com/rules/axe/4.10/" + item["category"][4:]
                                              if item["category"].startswith("axe:") else None)
        issues.append(gate.issue(item["category"], f"{item['route']} ({', '.join(item['devices'])}): {item['detail']}",
                                 severity=item["severity"], fix_hint=fix))
    blocking = sum(i["severity"] == "P0" for i in issues)
    summary = f"{len(routes)} routes on desktop and mobile, {blocking} blocking, {len(issues) - blocking} advisory"
    return gate.result(GATE, "FAIL" if blocking else "PASS", summary, issues=issues,
                       evidence=evidence(checks, out), log_path=str(report))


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
    (out / "checks.json").unlink(missing_ok=True)
    task = (read_json(args.task_file, {}) if args.task_file else {}) or {}
    design = args.design.resolve() if args.design and args.design.is_file() else None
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
