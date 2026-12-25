"""Let the author see the page before delivering: one picture of the screens, one of each animation, and what would be rejected."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shlex
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # The agent runs it from its own folder and shell.

from flock.common import io, paths  # noqa: E402

import detector  # noqa: E402
import slop_lint  # noqa: E402
import visual_check  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path("."))
    parser.add_argument("--serve", default="", help='Server command with {port}, for example "npm run dev -- --port {port}"')
    parser.add_argument("--route", default="/")
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    out = workspace / paths.STATE_DIR / "design"
    out.mkdir(parents=True, exist_ok=True)
    for picture in [out / "look.jpg", *out.glob("motion_*.jpg")]:
        picture.unlink(missing_ok=True)
    design = workspace / "DESIGN.md"
    command = [part.strip("\"'") for part in shlex.split(args.serve, posix=False)]
    preview = {"command": command, "url": "http://127.0.0.1:{port}", "routes": [args.route]}
    contract = design if design.is_file() else None
    try:
        with tempfile.TemporaryDirectory(prefix="flock-look-", ignore_cleanup_errors=True) as scratch, ThreadPoolExecutor() as pool:
            # The same check that Flock will run later, at the same time as the pictures.
            check = pool.submit(visual_check.run, workspace, {"preview": preview}, Path(scratch), contract)
            done, _ = visual_check.browse(workspace, {"preview": preview}, out, contract, quick=True)
            try:
                blocking = [i for i in check.result()["issues"] if i["severity"] == "P0"]
            except (visual_check.ServerError, RuntimeError):
                blocking = []  # Some servers do not run twice at once. The pictures are what matters here.
            for strip in Path(scratch).glob("motion_*.jpg"):
                shutil.copy(strip, out)
    except (visual_check.Skip, visual_check.ServerError, OSError) as exc:
        print(f"Could not look at the page: {exc}")
        return 1
    ready = [p.relative_to(workspace).as_posix() for p in [out / "look.jpg", *sorted(out.glob("motion_*.jpg"))] if p.is_file()]
    if done.code or not ready:
        print(f"Could not look at the page: {done.output[-600:].strip()}")
        return 1
    print("Open: " + ", ".join(ready))
    for issue in blocking[:6]:
        print(f"Fix before delivering: {issue['rule']}: {io.clip(issue['message'], 260)}")
    advice = slop_lint.lint(workspace, None, contract)[0] + detector.scan(workspace, slop_lint.ui_files(workspace))
    for issue in sorted(advice, key=lambda i: i["severity"])[:6]:
        print(f"Worth fixing: {issue['file']}:{issue['line'] or 1} {io.clip(issue['message'], 160)}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
