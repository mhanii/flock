"""The frontend pack honours its contract with the core and catches what it promises to catch."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "packs" / "frontend"
for entry in (ROOT, PACK, PACK / "foundation"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from flock.common import schema  # noqa: E402

import context  # noqa: E402
import design_recipes  # noqa: E402
import design_selector as selector  # noqa: E402
import foundation  # noqa: E402
import install  # noqa: E402
import palette  # noqa: E402
import slop_lint  # noqa: E402
import visual_check  # noqa: E402

CLEAN = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pedidos de hoy</title><style>
/* No bg-blue-500, Lorem ipsum or transition: all here */
body { margin: 0; padding: 24px; background: #FAFAFA; color: #0A0A0A; font: 16px/1.5 "Instrument Sans", sans-serif; }
h1 { font-size: 32px; margin: 0 0 12px; }
button { min-height: 44px; padding: 0 20px; border: 0; background: #17324D; color: #fff; transition: transform 160ms ease-out; }
@media (prefers-reduced-motion: reduce) { * { transition-duration: 1ms !important; } }
</style></head><body><!-- John Doe --><main><h1>Pedidos de hoy</h1><p>Mesa 4, 38,50 euros, lista a las 21:15.</p>
<button>Cobrar mesa 4</button></main></body></html>"""

SLOPPY = """export function App() {
  const onBad = () => window.alert("oops");
  return (
    <div className="bg-gradient-to-r from-purple-500 to-indigo-600 transition-all animate-bounce">
      <h1 className="bg-clip-text text-transparent">Revolutionary AI</h1>
      <p>Lorem ipsum dolor sit amet</p>
      <button onClick={onBad} className="bg-blue-500">Launch \U0001F680</button>
      <div className="card hover:scale-105">Plans</div>
      <pre>{JSON.stringify({ debug: true })}</pre>
    </div>
  );
}
"""
SLOPPY_CSS = """body { font-family: Arial, sans-serif; }
.btn { transition: width 300ms ease; box-shadow: 0 0 32px rgba(139, 92, 246, 0.7); }
"""

# Legitimate code that older versions of the rules used to flag.
FINE = {
    "Seo.tsx": '<script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(data) }} />',
    "Pager.tsx": 'const confirm = useConfirm();\n<p onClick={() => confirm("x")}>Item 1 of 12</p>',
    "Track.tsx": "<Marquee seamless loop /> // never use alert() here",
    "a.css": ".x { transition: border-left-color 100ms; box-shadow: 0 8px 32px rgba(255, 255, 255, 0.1); }\n"
             "@font-face { font-family: Roboto; src: url(r.woff2); }\n@media (prefers-reduced-motion: reduce) {}",
}


class PackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def pack(self, script: str, *args) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(PACK / script), *map(str, args)], cwd=self.root, capture_output=True,
                              text=True, encoding="utf-8", env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=300)

    def gate(self, script: str, *args) -> tuple[int, dict]:
        done = self.pack(script, *args)
        self.assertEqual(done.stderr, "")
        result = json.loads(done.stdout)
        self.assertEqual(schema.check(result, "gate_result"), [])
        return done.returncode, result

    def test_manifest(self):
        manifest = json.loads((PACK / "pack.json").read_text(encoding="utf-8"))
        self.assertEqual(schema.check(manifest, "pack_manifest"), [])
        gates = {g["id"]: g for g in manifest["gates"]}
        for variant in manifest["variants"].values():
            self.assertLessEqual(set(variant["gates"]), set(gates))
        argvs = [g["command"] for g in gates.values() if "command" in g] + list(manifest["hooks"].values())
        argvs += [manifest["variants"]["full"][k] for k in ("install", "check")]
        for argv in argvs:
            self.assertTrue((PACK / argv[1].replace("{pack}/", "")).is_file(), argv[1])
        self.assertTrue((PACK / gates["frontend:visual_review"]["rubric"]).is_file())
        self.assertLessEqual(len((PACK / manifest["rules"]).read_text(encoding="utf-8").splitlines()), 70)

    def test_import_boundary(self):
        for path in PACK.rglob("*.py"):
            imports = re.findall(r"(?m)^\s*(?:from|import)\s+(flock[\w.]*)", path.read_text(encoding="utf-8"))
            self.assertTrue(all(i.startswith("flock.common") for i in imports), f"{path.name}: {imports}")

    def test_lint_catches_slop(self):
        self.write("src/App.tsx", SLOPPY)
        self.write("src/site.css", SLOPPY_CSS)
        self.write("node_modules/x/bad.css", SLOPPY_CSS)
        code, result = self.gate("slop_lint.py", "--workspace", self.root)
        self.assertEqual((code, result["verdict"]), (1, "FAIL"))
        self.assertEqual({i["rule"] for i in result["issues"]}, {
            "ai-purple-gradient", "gradient-heading-text", "placeholder-copy", "blocking-dialog-api", "emoji-ui-icon",
            "raw-json-dump", "transition-all-ban", "layout-prop-transition", "gratuitous-loop-animation",
            "default-tailwind-blue-cta", "buzzword-copy", "generic-font-only", "missing-reduced-motion",
            "hover-scale-card", "neon-glow-shadow"})
        self.assertFalse([i for i in result["issues"] if "node_modules" in i["file"]])

    def test_lint_passes_clean_code(self):
        self.write("index.html", CLEAN)
        for name, text in FINE.items():
            self.write(name, text)
        code, result = self.gate("slop_lint.py", "--workspace", self.root)
        self.assertEqual((code, result["verdict"], result["issues"]), (0, "PASS", []))

    def test_lint_reads_only_changed_files(self):
        self.write("index.html", CLEAN)
        self.write("old.tsx", SLOPPY)
        changed = self.write("changed.json", json.dumps(["index.html", "gone.css", "api.py"]))
        _, result = self.gate("slop_lint.py", "--workspace", self.root, "--changed-file", changed)
        self.assertEqual((result["verdict"], result["issues"]), ("PASS", []))
        changed.write_text(json.dumps(["api.py"]), encoding="utf-8")
        self.assertEqual(self.gate("slop_lint.py", "--workspace", self.root, "--changed-file", changed)[1]["verdict"], "SKIPPED")

    def test_curated_presets(self):
        presets = sorted((PACK / "presets").glob("*.md"))
        self.assertEqual(len(presets), 8)
        for path in presets:
            text = path.read_text(encoding="utf-8")
            self.assertEqual(selector.validate(text), [], path.name)
            self.assertFalse(palette.is_generic_accent(selector.read_tokens(text)["--accent"]), path.name)
            self.assertNotRegex(text, r"(?i)judge|hackathon|vault|bodega|harness")

    def test_selector_outputs(self):
        domains = [r["Product Type"] for r in selector._table("colors")][:80]
        curated = [i["id"] for i in selector.catalog() if i["style"] is None]
        seen = set()
        for domain in domains:
            for history in ([], curated):
                chosen, text = selector.select(domain, history)
                seen.add(chosen)
                self.assertEqual(selector.validate(text), [], f"{domain}: {chosen}")
                self.assertFalse(palette.is_generic_accent(selector.read_tokens(text)["--accent"]), domain)
        self.assertGreater(len(seen), 15)
        self.assertFalse(seen & selector.GIMMICKS)
        for item in selector.catalog():
            self.assertEqual(selector.validate(selector.select("dark analytics", preset=item["id"])[1]), [], item["id"])

    def test_selector_understands_the_goal(self):
        self.assertEqual(selector.select("Panel de facturación para autónomos")[0], "soft-operational-precision")
        self.assertEqual(selector.select("App de hábitos")[0], "playful-consumer")
        self.assertIn("--accent: #6B2FB3", selector.select("Un CRM con nuestro color #6B2FB3")[1])
        tokens = selector.read_tokens(selector.select("Red social para corredores en modo oscuro")[1])
        self.assertTrue(palette.is_dark(tokens["--bg"]))

    def test_prepare_rotates_and_respects_an_existing_design(self):
        goal, history = self.write("goal.txt", "Analytics dashboard for finance"), self.root / "history.json"
        for name in ("one", "two"):
            (self.root / name).mkdir()
            done = self.pack("prepare.py", "--workspace", self.root / name, "--goal-file", goal, "--history-file", history)
            self.assertEqual(done.returncode, 0, done.stderr)
        used = json.loads(history.read_text(encoding="utf-8"))
        self.assertEqual(len(set(used)), 2)
        own = self.write("three/DESIGN.md", "# Mine\n")
        self.pack("prepare.py", "--workspace", own.parent, "--goal-file", goal, "--history-file", history)
        self.assertEqual(own.read_text(encoding="utf-8"), "# Mine\n")
        self.assertEqual(json.loads(history.read_text(encoding="utf-8")), used)

    def test_context_is_short_and_only_for_ui(self):
        task = {"title": "Revenue chart", "what": "Dashboard with a revenue chart", "scope": ["src/Chart.tsx"], "role": None}
        for item in selector.catalog():
            self.write("DESIGN.md", selector.select("analytics", preset=item["id"])[1])
            text = context.build(self.root, task)
            self.assertLessEqual(len(text), context.LIMIT, item["id"])
            for part in ("--accent:", "Font pairing", "Spacing scale", "Recipe: charts-data-viz", "foundation.py"):
                self.assertIn(part, text, item["id"])
        backend = self.write("task.json", json.dumps({"title": "Add login endpoint", "what": "JWT", "scope": ["api/auth.py"], "role": "backend"}))
        self.assertEqual(self.pack("context.py", "--workspace", self.root, "--task-file", backend).stdout, "")

    def test_recipes_and_foundation(self):
        for recipe in design_recipes.RECIPES:
            self.assertGreater(len(design_recipes.essentials(recipe)), 300, recipe)
        for item in selector.catalog():
            css = foundation.tokens_css(selector.select("travel", preset=item["id"])[1])
            for part in ("@import url(", "--accent: #", "--text-display: ", ":focus-visible", "prefers-reduced-motion", "tabular-nums"):
                self.assertIn(part, css)
            self.assertEqual(slop_lint.scan(Path("tokens.css"), "tokens.css", css, set()), [], item["id"])

    def test_visual_check_without_anything_to_open(self):
        with self.assertRaises(visual_check.Skip):
            visual_check.plan_server(self.root, {}, 1)
        self.write("package.json", '{"scripts": {"dev": "vite"}}')
        self.write("index.html", '<script type="module" src="/src/main.tsx"></script>')
        self.assertEqual(visual_check.plan_server(self.root, {}, 81)[0][:3], ["npm", "run", "dev"])
        preview = {"command": ["serve", "--port={port}"], "url": "http://127.0.0.1:{port}", "routes": ["about"]}
        self.assertEqual(visual_check.plan_server(self.root, {"preview": preview}, 81)[:3],
                         (["serve", "--port=81"], "http://127.0.0.1:81", ["/about"]))

    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def test_visual_check_end_to_end(self):
        page = self.write("site/index.html", CLEAN)
        out = self.root / "artifacts" / "visual"
        args = ("--workspace", page.parent, "--out", out)
        code, result = self.gate("visual_check.py", *args)
        self.assertEqual((code, result["verdict"]), (0, "PASS"), result)
        names = [Path(p).name for p in result["evidence_paths"]]
        self.assertEqual(names[:4], ["1_home_desktop.png", "1_home_mobile.png", "1_home_desktop_full.png", "1_home_mobile_full.png"])

        page.write_text(CLEAN.replace("<main>", '<main><div id="wide" style="width:900px; color:#BBB">Tabla</div><img src="no.png" alt="Plato">'),
                        encoding="utf-8")
        code, result = self.gate("visual_check.py", *args)
        self.assertEqual((code, result["verdict"]), (1, "FAIL"))
        found = {i["rule"]: i["message"] for i in result["issues"]}
        self.assertIn("#wide", found["horizontal_overflow"])
        self.assertIn("mobile", found["horizontal_overflow"])
        self.assertIn("broken_image", found)
        self.assertIn("axe:color-contrast", found)

        task = self.write("task.json", json.dumps({"preview": {
            "command": ["python", "-c", "raise SystemExit('puerto roto')"], "url": "http://127.0.0.1:{port}", "routes": ["/"]}}))
        code, result = self.gate("visual_check.py", *args, "--task-file", task)
        self.assertEqual((code, result["verdict"]), (1, "FAIL"))
        self.assertIn("puerto roto", result["summary"])


if __name__ == "__main__":
    unittest.main()
