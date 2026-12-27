"""The frontend pack honours its contract with the core and catches what it promises to catch."""
from __future__ import annotations

import copy
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "packs" / "frontend"
for entry in (ROOT, PACK, PACK / "foundation"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from flock.common import proc, schema  # noqa: E402

import catalog  # noqa: E402
import context  # noqa: E402
import direction  # noqa: E402
import design_recipes  # noqa: E402
import design_selector as selector  # noqa: E402
import detector  # noqa: E402
import foundation  # noqa: E402
import install  # noqa: E402
import palette  # noqa: E402
import references  # noqa: E402
import skills  # noqa: E402
import taste  # noqa: E402

TASTE_IS_HERE, TASTE_IDS = taste.ready(), taste.ids
import slop_lint  # noqa: E402
import visual_check  # noqa: E402

CLEAN = """<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pedidos de hoy</title><meta name="theme-color" content="#FAFAFA"><style>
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


COMPOSITIONS = {"Bagel Fat One": "section", "Unbounded": "terrain", "Rubik Mono One": "stencil"}


def option(name: str, font: str, bg: str, accent: str, *, dark: bool = False) -> dict:
    ink, paper = ("#F4F4F0", "#1B1D22") if dark else ("#17181A", "#FFFFFF")
    return {
        "name": name, "idea": "El expediente viaja por la mesa de pata en pata hasta la persona que decide. " * 2, "why": "Se entiende sin leer.",
        "references": ["family", "sentry"], "story": ["Hero: what the company does", "How data becomes a decision", "Where the data comes from", "The team at work on a case", "Try it", "Contact"],
        "stage": "page", "composition_id": COMPOSITIONS[font], "facts": "Agents read customer data and prepare decisions for people", "words": {
            "title": "Tus datos deciden contigo", "context": "Cada propuesta llega con sus pruebas.", "menu": ["Cómo funciona"], "action": "Ver un caso"},
        "palette": {"bg": bg, "surface": paper, "surface_elevated": paper, "border": "#8A8A80", "text_primary": ink, "text_secondary": ink,
                    "accent": accent, "accent_fg": "#FFFFFF", "success": "#15803D", "warn": "#92600A", "danger": "#B42318",
                    "extra": [{"name": "Cangrejo", "hex": "#D9482B", "use": "The crab"}, {"name": "Caballo", "hex": "#7A5230", "use": "The horse"}]},
        "type": {"display_font": font, "body_font": "Figtree", "mono_font": None, "display_px": 104, "display_mobile_px": 44, "display_weight": 800,
                 "display_leading": 0.95, "display_tracking_em": -0.03, "heading_px": 28, "body_px": 17},
        "shape": {"control_px": 14, "panel_px": 24, "edges": "2px ink outline, hard bottom edge on buttons"},
        "dials": {"variance": 8, "motion": 8, "density": 4}, "composition": "One long desk crosses the screen and bleeds off both sides. " * 6,
        "first_view_desktop": "The desk with four animals at work and the letter in flight. " * 5, "first_view_mobile": "One animal at a time. " * 6,
        "signature": "The letter lands, each animal stamps it and passes it on. " * 6, "motion": [{"id": f"letter-{n}", "trigger": "scroll" if n == 4 else "click", "duration_ms": 600, "what": "The letter moves along the desk, ease-out"} for n in range(5)],
        "technique": ["css"],
        "characters": "Round heads, two dots for eyes, one prop each. " * 9, "avoid": ["robots", "chat bubbles"]}


ANSWER = {
    "subject": {"kind": "company", "what": "Una empresa cuyos agentes usan los datos del cliente para decidir", "offer": "Decisiones preparadas con pruebas",
                "audience": "Equipos de operaciones", "proof": "Cada propuesta cita los registros que ha leído",
                "understand": ["Convertimos tus datos en decisiones", "Siempre decides tú"]},
    "brand": {"given": None, "suggestions": [{"name": n, "why": "Corto y serio"} for n in ("Veredia", "Datum Uno", "Criba")]},
    "asked": ["Avatares de animales muy graciosos y amigables", "Que el usuario acepte o modifique la sugerencia"], "ambition": "showcase", "format": "site",
          "recipes": ["characters", "showcase-story"], "recommended": 2, "options": [
              option("La mesa larga", "Bagel Fat One", "#FFFFFF", "#B4441C"), option("Turno de noche", "Unbounded", "#14161B", "#F2A65A", dark=True),
              option("Sello de goma", "Rubik Mono One", "#BFE3C6", "#1F3D8A")]}


def exists(font: str) -> str:
    return "" if font == "Nope Sans" else font.replace(" ", "+") + ":wght@400;700"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class PackTests(unittest.TestCase):
    def setUp(self):
        # The same result with and without Taste on this computer. Its own test uses the real one.
        for name, value in (("ids", {"section", "terrain", "stencil"}), ("ready", False), ("propose", ([], []))):
            patch = mock.patch.object(taste, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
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
        rules = (PACK / manifest["rules"]).read_text(encoding="utf-8")
        self.assertLessEqual(len(rules) + context.LIMIT, 9700, "what a UI task reads at most")
        self.assertTrue(all((PACK / f).is_file() for f in manifest["code_review"]))
        for step in ("brief", "check", "apply", "prototype", "prototype_check"):
            self.assertTrue((PACK / manifest["direction"][step][1].replace("{pack}/", "")).is_file())
        self.assertLessEqual(set(manifest["direction"]["prototype_reviews"]), set(gates))
        self.assertEqual(manifest["direction"]["prototype_pictures"], direction.PICTURES)
        self.assertLessEqual({r for r in manifest["optional_rules"]}, set(visual_check.FIXES))
        self.assertFalse({r for r in manifest["optional_rules"]} & {"runtime_error", "motion.error", "broken_image"})
        for name in ("stranger.md", "fresh_review.md", "refine.md", "prototype.md"):
            self.assertTrue((PACK / name).is_file())
        recipes = json.loads((PACK / manifest["direction"]["schema"]).read_text(encoding="utf-8"))["properties"]["recipes"]["items"]["enum"]
        self.assertEqual(sorted([*recipes, "webgl-in-a-page"]), sorted(design_recipes.RECIPES), "the technique brings WebGL, not the director")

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

    def test_lint_sees_what_a_picture_does_not_show(self):
        rules = {"missing-autocomplete", "zoom-blocked", "missing-theme-color"}
        head = '<html><head><meta name="viewport" content="width=device-width{}">{}</head><body>{}</body></html>'
        bad = head.format(", maximum-scale=1", "", '<input type="email" name="correo">')
        good = head.format(", maximum-scale=5", '<meta name="theme-color" content="#fff">', '<input type="email" autocomplete="email"><input type="search">')
        react = '<input type="tel" onChange={e => set(e.target.value)} autoComplete="tel" /><input type="email" onChange={e => go(e)} />'
        for name, text, expected in (("a.html", bad, rules), ("a.html", good, set()), ("a.tsx", react, {"missing-autocomplete"})):
            found = [i for i in slop_lint.scan(Path(name), name, text, set()) if i["rule"] in rules]
            self.assertEqual({i["rule"] for i in found}, expected, text)
            self.assertEqual({i["severity"] for i in found} - {"P1"}, set(), "advice, it never blocks")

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
            for part in ("--accent:", "Font pairing", "Spacing scale", "flock/charts-data-viz.md", "craft-floor.md", "foundation.py"):
                self.assertIn(part, text, item["id"])
        backend = self.write("task.json", json.dumps({"title": "Add login endpoint", "what": "JWT", "scope": ["api/auth.py"], "role": "backend"}))
        self.assertEqual(self.pack("context.py", "--workspace", self.root, "--task-file", backend).stdout, "")

    def test_catalog_offers_few_and_fitting_pieces(self):
        for entry in json.loads(catalog.FILE.read_text(encoding="utf-8")).values():
            self.assertTrue(all(entry[k] for k in ("name", "license", "for", "find", "add")), entry)
        agents = "Ambition: product\nFormat: dashboard\nTechnique: motion\n"
        self.assertEqual([c["name"] for c in catalog.choose(agents, ["agentic-ui"], self.root)], ["Transitions.dev"], "plain HTML gets no React")
        self.write("web/package.json", '{"dependencies": {"react": "19"}}')
        self.assertEqual([c["name"] for c in catalog.choose(agents, ["agentic-ui"], self.root)], ["affectUI", "BoardUI", "beUI"])
        self.assertEqual([c["name"] for c in catalog.choose("Technique: webgl\nFormat: site", ["charts-data-viz"], self.root)], ["Evil Charts", "Paper Shaders", "beUI"])
        self.assertLess(len(catalog.block(agents, ["agentic-ui"], self.root)), 1400)
        self.assertEqual(catalog.block("Ambition: utility", [], self.root), "")

    def test_skills_are_word_for_word(self):
        """Nobody edits what other people wrote: our rules go in our files. To update one, copy its folder and its new hash."""
        for name, source in skills.sources().items():
            self.assertEqual(skills.digest(skills.HOME / name), source["sha256"], name)
            self.assertTrue((skills.HOME / name / "LICENSE").is_file(), name)
            self.assertRegex(source["commit"], r"^[0-9a-f]{40}$")
            self.assertIn(source["repository"].split("github.com/")[1], (ROOT / "NOTICE.md").read_text(encoding="utf-8"))

    def test_each_design_gets_its_skills_and_no_rival_ones(self):
        beat = "- Motion `{}` ({}, 900 ms): x\n"
        for technique in ("css", "motion", "gsap", "three", "webgl", "gsap, three"):
            for kind, ambition, dial in (("tool", "utility", 2), ("product", "product", 5), ("company", "showcase", 9)):
                for triggers in ((), ("scroll", "drag", "click")):
                    self.write("package.json", '{"dependencies": {"react": "19"}}')
                    design = f"Kind: {kind}\nAmbition: {ambition}\nTechnique: {technique}\nDials: variance=5/10 | motion={dial}/10 | density=5/10\n" + "".join(
                        beat.format(t, t) for t in triggers)
                    self.assertEqual(skills.choose(design + "Format: site\n", self.root, composed=True)[0][0], skills.TASTE)
                    self.assertNotIn(skills.TASTE, sum(skills.choose(design + "Format: dashboard\n", self.root, composed=True), []), "tools are Impeccable's")
                    read, later = skills.choose(design, self.root)
                    names = [n for n, _ in read + later]
                    self.assertEqual(len(names), len(set(names)), "listed twice")
                    self.assertLessEqual(len(read), 3, (technique, ambition, triggers))
                    text = skills.block(design, ["characters"], self.root)
                    self.assertLess(len(text), 3600)
                    lent = {p.relative_to(self.root / skills.LENT).as_posix() for p in (self.root / skills.LENT).rglob("*") if p.is_file()}
                    self.assertLessEqual({*names, "flock/characters.md"}, lent)
                    # One owner per subject, and nothing that asks the person, picks a look or runs an installer.
                    self.assertFalse([p for p in lent if not p.endswith(".md")])
                    self.assertFalse(lent & {f"impeccable/reference/{n}.md" for n in ("animate", "overdrive", "new-work", "init", "document", "live", "shape")})
                    self.assertEqual("gsap/gsap-timeline/SKILL.md" in lent, "gsap" in technique)
                    self.assertEqual("three/threejs-fundamentals/SKILL.md" in lent, "three" in technique)
                    self.assertEqual("emil/animate/SKILL.md" in lent, dial >= 4)
        self.assertEqual([n for n, _ in skills.choose("Kind: tool\nAmbition: utility\nDials: motion=2/10", self.root)[0]],
                         ["impeccable/reference/craft-floor.md", "impeccable/reference/operate.md"], "a small tool reads little")

    def test_taste_is_optional_and_verified(self):
        self.assertIn("is not in the list", " ".join(direction.problems({**ANSWER, "options": [{**ANSWER["options"][0], "composition_id": "inventada"}, *ANSWER["options"][1:]]}, lookup=exists)))
        mock.patch.stopall()
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            info = tarfile.TarInfo("taste-skill-x/skills/taste-skill/scripts/style.mjs")
            info.size = 3
            tar.addfile(info, io.BytesIO(b"bad"))
        with mock.patch.dict(os.environ, {"FLOCK_HOME": str(self.root / "home")}), mock.patch("builtins.print"):
            for answer in (mock.Mock(side_effect=OSError("sin red")), mock.Mock(return_value=io.BytesIO(archive.getvalue()))):
                with mock.patch.object(taste, "urlopen", answer):
                    self.assertFalse(taste.install())
                self.assertFalse(taste.ready(), "neither offline nor with other files")
            self.assertEqual(taste.propose("una web", self.root), ([], []))
            self.assertFalse(taste.start(self.root, direction.render(ANSWER, 1, exists)))

    @unittest.skipUnless(TASTE_IS_HERE and install.ready(install.node_home() / "node_modules"), "Taste Skill is not installed")
    def test_taste_composes_the_opening(self):
        mock.patch.stopall()
        lines, sheets = taste.propose("Una web para un tostadero de café", self.root / "out")
        self.assertEqual(([s.name for s in sheets], len(lines)), (["compositions-site.jpg", "compositions-dashboard.jpg"], 2))
        self.write("DESIGN.md", direction.render(ANSWER, 1, exists))
        text = context.build(self.root, {"title": "Portada", "what": "La web", "scope": ["index.html"]})
        for part in ("opening is already composed", "`taste/SKILL.md`", "`emil/choreograph/SKILL.md`"):
            self.assertIn(part, text)
        start = self.root / taste.START
        self.assertIn("Tus datos deciden contigo", (start / "opening.html").read_text(encoding="utf-8"))
        self.assertIn("DESIGN.md asks for Bagel Fat One", (start / "GUIDE.txt").read_text(encoding="utf-8"))
        self.assertTrue((start / "story" / "sequence.txt").is_file())
        moved = self.root / "moved"  # Taste adds to some folders where the title goes: spectrum-low-left.
        moved.mkdir()
        self.assertTrue(taste.start(moved, direction.render(ANSWER, 1, exists).replace("Composition: section", "Composition: spectrum")))
        self.assertIn('class="ts-spectrum"', (moved / taste.START / "opening.html").read_text(encoding="utf-8"))
        (start / "opening.html").write_text("mío", encoding="utf-8")
        context.build(self.root, {"title": "Portada", "what": "La web", "scope": ["index.html"]})
        self.assertEqual((start / "opening.html").read_text(encoding="utf-8"), "mío", "work in progress is not overwritten")

    def test_detector_is_optional_and_verified(self):
        page = self.write("site/a.html", "<style>.x{border-left:4px solid red;border-radius:12px;padding:20px}</style><h1>Hola</h1><div class='x'>Uno</div>")
        with mock.patch.dict(os.environ, {"FLOCK_HOME": str(self.root / "home")}), mock.patch("builtins.print"):
            self.assertEqual(detector.scan(page.parent, [page]), [])
            with mock.patch.object(detector, "urlopen", return_value=io.BytesIO(b"another program")):
                self.assertFalse(detector.install())
            self.assertIsNone(detector.program(), "a file with another hash is never kept")

    def test_direction_becomes_a_design_that_the_task_can_read(self):
        self.assertEqual(direction.problems(ANSWER, lookup=exists), [])
        asked = direction.question(ANSWER)
        self.assertEqual((asked["recommended"], len(asked["options"])), (2, 3))
        for part in ("Lo que he entendido: Una empresa cuyos agentes", "No me has dado el nombre", "- Criba:", "«2, nombre Veredia»"):
            self.assertIn(part, asked["text"])
        self.assertLess(len(asked["text"]), 4000)
        for choice in (1, 2, 3):
            text = direction.render(ANSWER, choice, exists)
            self.assertEqual(palette.contrast_errors(selector.read_tokens(text)), [])
            self.assertLess(len(text), 10000, "the reviewer reads it whole")
            css = foundation.tokens_css(text)
            for part in ("--cangrejo: #D9482B", "clamp(44px", "family=Figtree", "--radius-panel: 24px"):
                self.assertIn(part, css)
            self.assertEqual(slop_lint.scan(Path("t.css"), "t.css", css, set()), [])
            self.write("DESIGN.md", text)
            seen = context.build(self.root, {"title": "Portada", "what": "La web", "scope": ["index.html"]})
            self.assertLessEqual(len(seen), context.SHOWCASE)
            for part in ("This is: Una empresa cuyos agentes", "must understand (2)", "Brand name: `Veredia` (provisional", "Part 4:", "Signature moment", "Characters:", "--cangrejo", "flock/characters.md", "flock/showcase-story.md", "emil/animate/SKILL.md", "emil/choreograph/SKILL.md", "look.py", "foundation.py"):
                self.assertIn(part, seen)
        self.assertEqual(visual_check.motion_dial(self.root / "DESIGN.md"), 8)
        self.assertEqual(visual_check.beats(self.root / "DESIGN.md")[1], {"id": "letter-1", "trigger": "click", "duration_ms": 600})

    def test_direction_rejects_what_a_director_must_fix(self):
        def wrong(change, **more):
            answer = copy.deepcopy(ANSWER)
            change(answer)
            return " ".join(direction.problems(answer, lookup=exists, **more))
        self.assertIn("not on Google Fonts", wrong(lambda a: a["options"][0]["type"].update(body_font="Nope Sans")))
        self.assertIn("no character", wrong(lambda a: a["options"][0]["type"].update(display_font="Inter")))
        self.assertIn("signature", wrong(lambda a: a["options"][1].update(signature=None)))
        self.assertIn("options 1 and 3 share", wrong(lambda a: a["options"].__setitem__(2, copy.deepcopy(a["options"][0]))))
        self.assertIn("recent project", wrong(lambda a: None, recent=[{"font": "Unbounded"}]))
        self.assertIn("falta", wrong(lambda a: a.pop("asked")))
        self.assertIn("never says 'Oficina de Patas'", wrong(lambda a: a["brand"].update(given="Oficina de Patas"), goal="Somos una empresa de agentes"))
        self.assertEqual(wrong(lambda a: a["brand"].update(given="Criba", suggestions=[]), goal="Somos Criba, una empresa"), "")
        self.assertIn("suggest at least three", wrong(lambda a: a["brand"].update(suggestions=[])))
        self.assertIn("title of an option", wrong(lambda a: a["brand"]["suggestions"][0].update(name="Turno de noche")))
        self.assertIn("at least six parts", wrong(lambda a: a["options"][0].update(story=["Demo"])))
        self.assertIn("same id", wrong(lambda a: a["options"][0]["motion"][1].update(id="letter-0")))
        self.assertIn("not a real duration", wrong(lambda a: a["options"][0]["motion"][0].update(duration_ms=0)))
        self.assertIn("nothing answers the visitor", wrong(lambda a: a["options"][0]["motion"].pop()))
        living = wrong(lambda a: a["asked"].append("Que la función esté de fondo e interactúe con el ratón"))
        self.assertIn("stage must be 'background'", living)
        self.assertIn("answers the pointer", living)

        def alive(answer):
            answer["asked"].append("Que la función esté de fondo e interactúe con el ratón")
            for o in answer["options"]:
                o.update(stage="background", composition_id=None)
                o["motion"][0]["trigger"] = "pointer"
        self.assertEqual(wrong(alive), "", "a background needs no composition")
        self.assertIn("must be null", wrong(lambda a: a["options"][0].update(stage="background")))
        faint = copy.deepcopy(ANSWER["options"][0]["palette"]) | {"text_secondary": "#CCCCCC", "accent": "#FFE9A8"}
        self.assertEqual(palette.contrast_errors(direction.tokens(faint)), [], "contrast is repaired, not argued about")

    def test_the_check_of_a_direction_does_not_invent_orders(self):
        def said(text, **more):
            return " ".join(direction.problems({**ANSWER, "asked": [text]}, lookup=exists, **more))
        still = copy.deepcopy(ANSWER)
        for o in still["options"]:
            o["motion"] = [{**m, "trigger": "drag"} for m in o["motion"]]
        for text in ("Fondo blanco y que el fondo sea muy claro", "I want a white background", "Con el color de fondo de la marca", "Con música de fondo"):
            self.assertEqual(said(text), "", text)
        for text in ("El fondo se mueve", "An animated background", "Que la función esté de fondo, no en un recuadro"):
            self.assertIn("stage must be", said(text), text)
        self.assertEqual(direction.problems({**still, "asked": ["Una sola pantalla, sin scroll"]}, lookup=exists), [])
        self.assertIn("answers the scroll", " ".join(direction.problems({**still, "asked": ["Que cambie con el scroll"]}, lookup=exists)))

    def test_a_direction_hears_all_that_was_asked_and_answered(self):
        self.assertEqual(direction.problems({**ANSWER, "asked": [f"Cosa {n}" for n in range(12)]}, lookup=exists), [])
        answer = copy.deepcopy(ANSWER)
        answer["brand"].update(given="Nube", suggestions=[])
        for o in answer["options"]:
            o["type"]["body_font"] = "Nope Sans"
            o["motion"] = [{**m, "id": f"b-{n}", "duration_ms": 0} for n, m in enumerate(o["motion"])]
        self.assertGreater(len(direction.problems(answer, lookup=exists)), 10, "it has one more try, so it hears everything")
        self.write("goal.txt", "Una web de agentes")
        self.write("note.txt", "La marca se llama Nube")
        self.write("answer.json", json.dumps(answer))
        argv = json.loads((PACK / "pack.json").read_text(encoding="utf-8"))["direction"]["check"]
        files = {"python": sys.executable, "pack": PACK, "workspace": self.root, "history_file": self.root / "none.json", "goal_file": self.root / "goal.txt",
                 "answer_file": self.root / "answer.json", "note_file": self.root / "note.txt"}
        for key, value in files.items():
            argv = [a.replace("{" + key + "}", str(value)) for a in argv]
        done = proc.run(argv, cwd=self.root, timeout=120, env=proc.clean_env({"PYTHONPATH": str(PACK.parents[1])}))
        self.assertIn("0 ms", done.output)
        self.assertNotIn("the brief never says", done.output, "the name came in the answer to an earlier proposal")

    def test_a_composition_belongs_to_its_format(self):
        site, tool = [COMPOSITIONS[o["type"]["display_font"]] for o in ANSWER["options"]], "directory"
        with mock.patch.object(taste, "ids", TASTE_IDS), mock.patch.object(taste, "options", lambda kind: [{"id": i} for i in ([tool] if kind == "dashboard" else site)]):
            self.assertEqual(direction.problems(ANSWER, lookup=exists), [])
            self.assertEqual(direction.problems({**ANSWER, "format": "place"}, lookup=exists), [])
            self.assertIn("not one for the format 'dashboard'", " ".join(direction.problems({**ANSWER, "format": "dashboard"}, lookup=exists)))

    def test_the_director_knows_if_the_project_is_react(self):
        self.assertIn("does not use React", direction.brief(self.root, "una web", self.root / "h.json", self.root / "out", pictures=False)["text"])
        self.write("package.json", '{"dependencies": {"react": "19"}}')
        self.assertIn("already uses React", direction.brief(self.root, "una web", self.root / "h.json", self.root / "out", pictures=False)["text"])

    def test_a_prototype_is_told_nothing_twice_nor_what_it_cannot_do(self):
        [first] = [p for p in direction.prototypes(ANSWER, self.root / "out", exists) if p["choice"] == 2]
        self.assertNotIn("npx", first["prompt"], "a page without a build installs nothing")
        self.write("DESIGN.md", (Path(first["folder"]) / "DESIGN.md").read_text(encoding="utf-8"))
        self.assertIn("npx", context.build(self.root, {"title": "Portada", "what": "La web", "scope": ["index.html"]}))
        (Path(first["folder"]) / "index.html").write_text("x", encoding="utf-8")
        words = "que el nombre aparezca de forma bonita " * 20
        [again] = direction.prototypes(ANSWER, self.root / "out", exists, choice=2, note=words)
        self.assertEqual(again["prompt"].count(words.strip()), 1)
        self.assertIn("Avatares de animales muy graciosos", again["prompt"])
        self.assertIn("Technique: css\n", direction.render({**ANSWER, "ambition": "utility", "options": [{**ANSWER["options"][0], "technique": ["gsap"]}]}, 1, exists))

    def test_the_words_of_the_person_reach_the_author_whole(self):
        """A planner once turned "alguna animación chula" into subtle animations."""
        answer = copy.deepcopy(ANSWER)
        long = "Que la función vaya mutando según bajo, muy muy smooth, e interactúe con el ratón. " * 9
        answer["asked"] = ["Alguna animación chula", long, *(f"Cosa {n}" for n in range(8))]
        self.write("DESIGN.md", direction.render(answer, 1, exists))
        seen = context.build(self.root, {"title": "Portada", "what": "Animaciones sutiles", "scope": ["index.html"]})
        self.assertLess(seen.index("Alguna animación chula"), seen.index("# Design for this task"))
        self.assertIn(long.strip(), seen)
        self.assertEqual(seen.count("Cosa 7"), 1)

    def test_two_prototypes_and_the_chosen_one_is_the_base(self):
        pieces = direction.prototypes(ANSWER, self.root / "out", exists)
        self.assertEqual([p["choice"] for p in pieces], [2, 1], "the recommended one and the boldest of the others")
        for piece in pieces:
            for part in ("opens with a double click", "Avatares de animales muy graciosos", "look.py"):
                self.assertIn(part, piece["prompt"])
            self.assertTrue((Path(piece["folder"]) / "DESIGN.md").is_file())
            self.assertEqual(direction.prototype_problems(Path(piece["folder"])), ["There is no index.html in this folder"])
        self.assertEqual(direction.prototypes({**ANSWER, "ambition": "utility"}, self.root / "other", exists), [], "a form does not need them")
        (Path(pieces[0]["folder"]) / "index.html").write_text("elegido", encoding="utf-8")
        words = "me gusta mucho pero que el nombre aparezca de forma bonita " * 60
        [again] = direction.prototypes(ANSWER, self.root / "out", exists, choice=2, note=words)
        self.assertEqual(again["folder"], pieces[0]["folder"], "the same one, not a new start")
        self.assertIn(words, again["prompt"])
        self.assertIn("sentence by sentence", again["prompt"])
        self.assertEqual((Path(again["folder"]) / "versions" / "1" / "index.html").read_text(encoding="utf-8"), "elegido", "the earlier one is kept")
        self.assertIn(words.strip(), (Path(again["folder"]) / "DESIGN.md").read_text(encoding="utf-8"))
        self.assertIn("Brand name: `Veredia` (provisional", (Path(again["folder"]) / "DESIGN.md").read_text(encoding="utf-8"), "a long text is not a name")
        site = self.root / "site"
        site.mkdir()
        direction.apply(site, ANSWER, 2, self.root / "history.json", exists, prototype=pieces[0]["folder"])
        self.assertEqual((site / "design/prototype/index.html").read_text(encoding="utf-8"), "elegido")
        seen = context.build(site, {"title": "Portada", "what": "La web", "scope": ["index.html"]})
        self.assertIn("The prototype that the person chose", seen)
        self.assertNotIn("already composed", seen)

    def test_a_living_background_gets_the_guides_that_allow_it(self):
        design = "Ambition: showcase\nTechnique: webgl\nFormat: portfolio\nStage: background\nDials: motion=8/10\nRecipes: living-background\nSource: director\n- Motion `field` (pointer, 300 ms): x\n"
        lead = [n for n, _ in skills.choose(design, self.root, composed=True)[0]]
        self.assertEqual(lead, ["impeccable/reference/craft-floor.md", "emil/choreograph/SKILL.md", "three/threejs-shaders/SKILL.md"], "Taste keeps every ground still")
        self.assertEqual(design_recipes.recommend("x", design), ["living-background"], "the other WebGL recipe says low contrast")

    def test_who_asks_for_sound_gets_its_guide(self):
        answer = copy.deepcopy(ANSWER)
        self.write("DESIGN.md", direction.render(answer, 1, exists))
        site = {"title": "Portada", "what": "La web", "scope": ["index.html"]}
        self.assertNotIn("sound.md", context.build(self.root, site))
        self.write("DESIGN.md", direction.render(answer, 1, exists, "al darle a copiar no hay sonido"))
        self.assertIn("flock/sound.md", context.build(self.root, site))

    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def test_the_journey_is_filmed(self):
        """The passage between sections, a jump from the menu, what opens, and the background without a word."""
        self.write("index.html", """<!doctype html><html lang="es"><meta name="viewport" content="width=device-width"><title>x</title>
            <style>body{margin:0}section{height:100vh}canvas{position:fixed;inset:0;width:100%;height:100%;z-index:-1;background:#8af}dialog{width:400px;height:300px}</style>
            <canvas></canvas><header><a href="#a">A</a><a href="#c">C</a></header><main><section id="a"><h1>Uno</h1><button onclick="d.showModal()">Abrir</button></section>
            <section id="b"><h2>Dos</h2></section><section id="c"><h2>Tres</h2></section></main><dialog id="d">Hola</dialog></html>""")
        config = self.write("c.json", json.dumps({"url": (self.root / "index.html").as_uri(), "out": str(self.root), "bare": True}))
        done = subprocess.run(["node", str(PACK / "walk.cjs"), str(config)], capture_output=True, text=True, env=install.node_env(install.node_home() / "node_modules"), timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        made = json.loads((self.root / "walk.json").read_text(encoding="utf-8"))
        self.assertEqual(made, ["walk_1_scroll.jpg", "walk_2_scroll.jpg", "walk_menu.jpg", "walk_open.jpg", "walk_phone.jpg", "bare_1.jpg", "bare_2.jpg", "bare_3.jpg"])
        self.assertTrue(all((self.root / name).stat().st_size > 1000 for name in made))
        self.assertEqual(json.loads((self.root / "walk_faults.json").read_text(encoding="utf-8")), [])

    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def test_a_jump_from_the_menu_ends_with_the_title_of_the_section(self):
        page = """<!doctype html><html lang="es"><meta name="viewport" content="width=device-width"><title>x</title><style>body{margin:0}section{height:100vh}header{position:fixed;z-index:2}</style>
            <header><a href="#a">Uno</a> <a href="#b">Dos</a> <a href="#c">Tres</a></header><main><section id="a"><h1>Uno</h1><p>Una portada con texto de sobra para leer</p></section>
            <section id="b"><h2>Dos</h2></section><section id="c"><h2>Tres</h2></section></main><script>%s</script></html>"""
        hides = 'document.querySelectorAll("header a").forEach(a=>a.onclick=()=>{const t=document.querySelector(a.hash+" h2");if(t){t.style.opacity=0;setTimeout(()=>{if(%s)t.style.opacity=1},400)}})'
        for name, script, lost in (("back", hides % "true", ""), ("gone", hides % 't.innerText!=="Dos"', "Dos")):
            folder = self.write(f"{name}/index.html", page % script).parent
            config = self.write(f"{name}/c.json", json.dumps({"url": (folder / "index.html").as_uri(), "out": str(folder), "bare": False}))
            subprocess.run(["node", str(PACK / "walk.cjs"), str(config)], check=True, env=install.node_env(install.node_home() / "node_modules"), timeout=120)
            faults = json.loads((folder / "walk_faults.json").read_text(encoding="utf-8"))
            self.assertEqual([f["message"].rpartition(": ")[2] for f in faults if f["rule"] == "lost_title"], [lost] if lost else [], name)

    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def test_one_notch_of_the_wheel_does_not_empty_the_first_screen(self):
        """It happened twice in one page: first because it waited for the pointer, and then because it faded in 120 px."""
        page = """<!doctype html><html lang="es"><meta name="viewport" content="width=device-width"><title>x</title><style>body{margin:0}section{height:100vh}h1{margin:0;padding-top:45vh}</style>
            <main><section id="a"><h1>Una portada con un titular que se lee entero</h1></section><section id="b"><h2>Dos</h2></section></main><script>%s</script></html>"""
        fades = 'const a=document.getElementById("a");addEventListener("scroll",()=>{a.style.opacity=Math.max(0,1-scrollY/%d)})'
        waits = 'const a=document.getElementById("a");a.style.opacity=0;addEventListener("pointermove",()=>{a.style.opacity=1})'
        for name, script, bad in (("soon", fades % 100, True), ("late", fades % 600, False), ("waits", waits, True)):
            folder = self.write(f"{name}/index.html", page % script).parent
            config = self.write(f"{name}/c.json", json.dumps({"url": (folder / "index.html").as_uri(), "out": str(folder), "bare": False}))
            subprocess.run(["node", str(PACK / "walk.cjs"), str(config)], check=True, env=install.node_env(install.node_home() / "node_modules"), timeout=120)
            faults = json.loads((folder / "walk_faults.json").read_text(encoding="utf-8"))
            self.assertEqual([f["rule"] for f in faults], ["empty_start"] if bad else [], name)

    def test_the_motion_catalogue_is_searched_by_what_is_wanted(self):
        import moves
        entries = [{"id": "title-assembles", "about": "text bold", "what": "Letters assemble from particles", "how": "900ms", "build": "canvas"},
                   {"id": "card-tilt", "about": "card quiet", "what": "A card tilts on hover", "how": "200ms", "build": "css"}]
        self.assertEqual([e["id"] for e in moves.search("cards that tilt when hovered or on hover", 1, entries)], ["card-tilt"])
        self.assertEqual(moves.search("zzz", 3, entries), [])
        if TASTE_IS_HERE:
            mock.patch.stopall()
            self.assertGreater(len(moves.library()), 600)
            self.assertTrue(moves.search("hover card preview", 5))
            lent = subprocess.run([sys.executable, moves.lend(self.root), "hover card preview"], cwd=self.root, capture_output=True, text=True, encoding="utf-8")
            self.assertIn("Measured:", lent.stdout, lent.stderr)

    def test_the_library_of_the_design_is_really_there(self):
        design = self.write("DESIGN.md", "Technique: css, gsap\n")
        self.write("package.json", '{"dependencies": {"astro": "5"}}')
        page = self.write("index.html", CLEAN)
        rules = lambda: [i["rule"] for i in slop_lint.lint(self.root, None, design)[0] if i["severity"] == "P0"]
        self.assertEqual(rules(), ["missing-technique"])
        page.write_text(CLEAN.replace("</main>", '</main><script src="https://cdn.jsdelivr.net/npm/gsap@3/dist/gsap.min.js"></script>'), encoding="utf-8")
        self.assertEqual(rules(), [])
        page.write_text(CLEAN, encoding="utf-8")
        self.write("package.json", '{"dependencies": {"gsap": "3"}}')
        self.assertEqual(rules(), [])

    def test_the_person_names_the_brand(self):
        for note, expected in (("nombre Criba", ("Criba", True)), ("Datum Uno", ("Datum Uno", True)), ("llámala «Faro Azul», y más oscuro", ("Faro Azul", True)),
                               ("más contraste", ("Veredia", False)), ("", ("Veredia", False))):
            self.assertEqual(direction.brand_name(ANSWER, note), expected, note)
        text = direction.render(ANSWER, 1, exists, "nombre Criba, y más contraste")
        self.assertIn("- Brand name: `Criba`\n", text)
        self.assertIn("The person added when choosing: nombre Criba, y más contraste", text)

    def test_direction_steps_from_the_command_line(self):
        goal, history, answer = self.write("goal.txt", "Una web de agentes"), self.root / "history.json", self.write("answer.json", json.dumps(ANSWER))
        home = {"FLOCK_HOME": str(self.root / "home")}
        base = ("--workspace", self.root, "--history-file", history)
        with mock.patch.dict(os.environ, home):
            done = self.pack("direction.py", "brief", *base, "--goal-file", goal, "--out", self.root / "out", "--variant", "light")
            assignment = json.loads(done.stdout)
            self.assertEqual(assignment["images"], [], "the light variant needs no browser")
            self.assertIn("family [playful, characters]", assignment["text"])
            history.write_text('["swiss-data-first"]', encoding="utf-8")
            self.assertEqual(direction.apply(self.root, ANSWER, 3, history, exists), "Sello de goma")
            self.assertEqual(json.loads(history.read_text(encoding="utf-8"))[1]["font"], "Rubik Mono One")
            self.assertIn("accent #1F3D8A", direction.brief(self.root / "site", "x", history, self.root / "out", pictures=False)["text"])
            self.assertEqual(self.pack("direction.py", "brief", *base, "--goal-file", goal, "--out", self.root / "out").stdout.strip(), "",
                             "an existing DESIGN.md is respected")
        self.assertTrue(answer.is_file())

    def test_references(self):
        library = references.library()
        self.assertGreaterEqual(len(library), 40)
        self.assertEqual(len({s["id"] for s in library}), len(library))
        self.assertTrue(all(s["url"].startswith("https://") and s["learn"] and s["tags"] for s in library))
        self.write("design/references/Mi boceto.png", "x")
        sites, files = references.given(self.root, "Como https://www.ejemplo.com/inicio. Y (https://otra.dev)")
        self.assertEqual([s["id"] for s in sites], ["yours-ejemplo", "yours-otra"])
        self.assertEqual([s["url"] for s in sites], ["https://www.ejemplo.com/inicio", "https://otra.dev"])
        self.assertEqual([m["id"] for m in references.adopt(files)], ["yours-mi-boceto"])
        with mock.patch.dict(os.environ, {"FLOCK_HOME": str(self.root / "home")}):
            self.assertEqual(references.lend(["yours-mi-boceto", "nada"], self.root), [".flock/design/yours-mi-boceto.png"])

    def test_each_reviewer_gets_its_own_pictures(self):
        """Every animation reaches the motion reviewer, and none of them takes the place of a page."""
        stills = [f"{n}_page_{d}{full}.png" for n in range(1, 4) for d in ("desktop", "mobile") for full in ("", "_full")]
        strips = [f"motion_{d}_{beat}.jpg" for beat in ("load", "open", "pay", "leave", "sort") for d in ("desktop", "mobile")]
        for name in stills + strips:
            self.write(name, "x")
        checks = [{"screenshot": f"{n}_page_{d}.png", "fullPage": f"{n}_page_{d}_full.png", "states": []}
                  for n in range(1, 4) for d in ("desktop", "mobile")]
        names = [Path(p).name for p in visual_check.evidence(checks, strips, self.root)]
        gates = {g["id"]: g for g in json.loads((PACK / "pack.json").read_text(encoding="utf-8"))["gates"]}
        seen = {gate: [n for n in names if fnmatch(n, gates[f"frontend:{gate}"].get("images", "*"))] for gate in ("visual_review", "motion_review")}
        self.assertEqual(sorted(seen["motion_review"]), sorted(strips))
        self.assertEqual(len(seen["visual_review"]), 10)
        self.assertLessEqual(set(seen["visual_review"]), set(stills))

    @unittest.skipIf(sys.platform == "win32", "Windows does not look for the browser under HOME")
    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def test_an_account_with_its_own_home_finds_the_browser(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.root)}):
            os.environ.pop("XDG_CACHE_HOME", None)
            self.assertTrue(install.ready(install.node_home() / "node_modules"))

    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def test_motion_is_seen(self):
        moving = CLEAN.replace("</main>", """<button data-testid="demo-start" onclick="document.querySelector('#c').style.transform='translateX(300px)'">Ver</button>
            <div id="c" style="width:60px;height:60px;background:#B4441C;transition:transform 900ms ease-out"></div></main>""")
        page = self.write("site/index.html", moving)
        self.write("site/DESIGN.md", "Dials: variance=8/10 | motion=8/10 | density=4/10\n")
        args = ("--workspace", page.parent, "--out", self.root / "visual", "--design", page.parent / "DESIGN.md")
        with ThreadPoolExecutor() as pool:
            check, look = pool.submit(self.gate, "visual_check.py", *args), pool.submit(self.pack, "look.py", "--workspace", page.parent)
            code, result = check.result()
            seen = look.result()
        self.assertEqual((code, result["verdict"]), (0, "PASS"), result)
        self.assertEqual([Path(p).name for p in result["evidence_paths"]][-2:], ["motion_desktop_click.jpg", "motion_mobile_click.jpg"])
        self.assertEqual(seen.stdout.strip(), "Open: .flock/design/look.jpg, .flock/design/motion_desktop_click.jpg, .flock/design/motion_mobile_click.jpg", seen.stderr)
        page.write_text(CLEAN.replace("<main>", '<main><p style="color:#CCC">Casi invisible</p>'), encoding="utf-8")
        with ThreadPoolExecutor() as pool:
            check, look = pool.submit(self.gate, "visual_check.py", *args), pool.submit(self.pack, "look.py", "--workspace", page.parent)
            code, result = check.result()
            seen = look.result()
        self.assertEqual((code, {i["rule"] for i in result["issues"] if i["severity"] == "P0"}), (1, {"no_motion", "axe:color-contrast"}))
        for rule in ("no_motion", "axe:color-contrast"):
            self.assertIn(f"Fix before delivering: {rule}", seen.stdout)

    def test_motion_faults_1(self):
        self.motion_faults(0)

    def test_motion_faults_2(self):
        self.motion_faults(1)

    def test_motion_faults_3(self):
        self.motion_faults(2)

    def test_motion_faults_4(self):
        self.motion_faults(3)

    def test_motion_faults_5(self):
        self.motion_faults(4)

    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def motion_faults(self, part: int):
        """One page per fault and clean pages made with different techniques. Each must get exactly its own verdict.
        In five parts, which can run at the same time."""
        cases = json.loads((ROOT / "tests" / "motion" / "cases.json").read_text(encoding="utf-8"))
        cases = dict(list(cases.items())[part::5])
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(ROOT / "tests" / "motion")))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def film(name: str) -> tuple[str, dict]:
            out = self.root / name
            out.mkdir()
            config = self.write(f"{name}/config.json", json.dumps({
                "url": f"http://127.0.0.1:{server.server_port}/{name}.html", "out": str(out), "beats": [cases[name]["beat"]]}))
            done = subprocess.run(["node", str(PACK / "motion_capture.cjs"), str(config)], capture_output=True, text=True,
                                  env=install.node_env(install.node_home() / "node_modules"), timeout=240)
            self.assertEqual(done.returncode, 0, done.stderr)
            return name, json.loads((out / "motion.json").read_text(encoding="utf-8"))
        with ThreadPoolExecutor(2) as pool:
            for name, seen in pool.map(film, cases):
                unsure = {*([] if seen["gpu"] else ["motion.jank"]), *([] if seen["plain"] is not None else ["motion.slow_without_gpu"])}  # A busy computer.
                expected = set(cases[name]["expect"]) - unsure
                with self.subTest(name):
                    self.assertEqual({i["rule"] for i in seen["issues"]} - unsure, expected, seen["issues"])
                    self.assertEqual(bool(seen["strips"]), name != "bad_missing")

    def test_recipes_and_foundation(self):
        for recipe in design_recipes.RECIPES:
            self.assertIn("\n## Essentials\n", design_recipes.load(recipe), recipe)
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
    def test_pages_are_drawn_by_the_graphics_card(self):
        """Drawn by the processor, a page with a large shader does not finish loading, and its author gets the blame."""
        probe = subprocess.run(["node", "-e", f"require({json.dumps(str(PACK / 'browser.cjs'))}).launch().then(async b => "
                                "{ console.log(b.real); await b.browser.close(); })"], capture_output=True, text=True,
                               env=install.node_env(install.node_home() / "node_modules"), timeout=60)
        if probe.stdout.strip() == "false":
            self.skipTest("There is no graphics card here")
        page = self.write("site/index.html", CLEAN.replace("</body>", """<script>
            const gl = document.createElement("canvas").getContext("webgl"), info = gl.getExtension("WEBGL_debug_renderer_info");
            if (/swiftshader|llvmpipe|software/i.test(gl.getParameter(info.UNMASKED_RENDERER_WEBGL))) throw new Error("drawn by the processor");
            </script></body>"""))
        code, result = self.gate("visual_check.py", "--workspace", page.parent, "--out", self.root / "visual")
        self.assertEqual((code, result["issues"]), (0, []))

    @unittest.skipUnless(install.ready(install.node_home() / "node_modules"), "Playwright is not installed")
    def test_visual_check_end_to_end(self):
        page = self.write("site/index.html", CLEAN)
        out = self.root / "artifacts" / "visual"
        args = ("--workspace", page.parent, "--out", out)
        code, result = self.gate("visual_check.py", *args)
        self.assertEqual((code, result["verdict"]), (0, "PASS"), result)
        names = [Path(p).name for p in result["evidence_paths"]]
        self.assertEqual(names[:5], ["1_home_desktop.png", "1_home_mobile.png", "1_home_wide.png", "1_home_desktop_full.png", "1_home_mobile_full.png"])

        page.write_text(CLEAN.replace("<main>", '<main><div id="wide" style="width:900px; color:#BBB">Tabla</div><img src="no.png" alt="Plato">'),
                        encoding="utf-8")
        code, result = self.gate("visual_check.py", *args)
        self.assertEqual((code, result["verdict"]), (1, "FAIL"))
        found = {i["rule"]: i["message"] for i in result["issues"]}
        self.assertIn("#wide", found["horizontal_overflow"])
        self.assertIn("mobile", found["horizontal_overflow"])
        self.assertIn("broken_image", found)
        self.assertIn("axe:color-contrast", found)

        # What matters is whether the page can be dragged sideways, not whether something sticks out. And who waits for a visitor gets one.
        page.write_text(CLEAN.replace("<main>", """<style>html{overflow-x:clip}main{visibility:hidden}main.seen{visibility:visible}</style>
            <script>setTimeout(() => addEventListener("pointermove", () => document.querySelector("main").classList.add("seen")), 50)</script>
            <main><div style="position:absolute;left:0;width:calc(100vw + 90px);height:9px"></div>"""), encoding="utf-8")
        code, result = self.gate("visual_check.py", *args)
        self.assertEqual([i for i in result["issues"] if i["rule"] == "horizontal_overflow"], [], result)
        outline = (out / "1_home_desktop_outline.txt").read_text(encoding="utf-8")
        self.assertGreater((out / "1_home_desktop.png").stat().st_size, 9000, "the page is in the picture")
        self.assertTrue(outline.strip())

        # What pushes the rest down after it has been painted, unless it had its place.
        late = '<div id="late" style="{}"></div><script>setTimeout(() => document.querySelector("#late").style.height = "320px", 400)</script><main>'
        for style, rules in (("", {"layout_shift"}), ("height:320px", set())):
            page.write_text(CLEAN.replace("<main>", late.format(style)), encoding="utf-8")
            code, result = self.gate("visual_check.py", *args)
            self.assertEqual((code, {i["rule"] for i in result["issues"]}), (0, rules), result)

        # In a showcase, two empty margins and the same link twice are reasons to send it back.
        links = '<nav><a href="/x">Proyectos</a></nav>'
        skip = '<a href="#m" style="position:absolute;left:0;top:-90px">Saltar</a>'
        page.write_text(CLEAN.replace("body { margin: 0;", "a { display: inline-block; padding: 14px; color: inherit; } body { margin: 0 auto; max-width: 900px;")
                        .replace("<main>", skip + links + "<main>").replace("</main>", "</main><footer>" + links + "</footer>"), encoding="utf-8")
        design = self.write("site/DESIGN.md", "Ambition: utility\nReferences: linear\nDials: motion=1/10\n")
        code, result = self.gate("visual_check.py", *args, "--design", design)
        self.assertEqual((code, {i["rule"] for i in result["issues"]}), (0, {"duplicate_link", "narrow_page"}), result)
        self.assertFalse([p for p in result["evidence_paths"] if "fresh_" in p])
        design.write_text(design.read_text(encoding="utf-8").replace("utility", "showcase"), encoding="utf-8")
        code, result = self.gate("visual_check.py", *args, "--design", design)
        self.assertEqual((code, {i["rule"] for i in result["issues"] if i["severity"] == "P0"}), (1, {"duplicate_link", "narrow_page"}))
        fresh = [Path(p).name for p in result["evidence_paths"] if "fresh_" in p]
        self.assertTrue(fresh and all(fnmatch(n, "fresh_*") for n in fresh))

        task = self.write("task.json", json.dumps({"preview": {
            "command": ["python", "-c", "raise SystemExit('puerto roto')"], "url": "http://127.0.0.1:{port}", "routes": ["/"]}}))
        code, result = self.gate("visual_check.py", *args, "--task-file", task)
        self.assertEqual((code, result["verdict"]), (1, "FAIL"))
        self.assertIn("puerto roto", result["summary"])


if __name__ == "__main__":
    unittest.main()
