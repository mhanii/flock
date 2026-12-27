"""The panel in a real browser, against its real server. Skipped where there is no Playwright."""
from __future__ import annotations

import json
import subprocess
import threading
import unittest
from unittest import mock

from flock.common import git
from flock.control import projects, web
from flock.control.session import Session
from flock.guards import hooks
from tests.helpers import TeamTest, plan, task


def has_browser() -> bool:
    try:
        return subprocess.run(["node", "-e", "require('playwright').chromium.launch().then(b => b.close())"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


PAGE = """const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: WIDTH, height: 900 } });
  const broken = [];
  page.on('pageerror', (error) => broken.push(error.message));
  page.setDefaultTimeout(10000);
  const said = (text) => page.waitForFunction((t) => !document.querySelector('#toast').hidden && document.querySelector('#toast').textContent.includes(t), text);
  await page.goto(URL);
  await page.waitForSelector('#rail a');
  const got = await (async () => { SCRIPT })();
  await browser.close();
  if (broken.length) throw new Error(broken.join('; '));
  console.log(JSON.stringify(got ?? null));
})().catch((error) => { console.error(error); process.exit(1); });"""


@unittest.skipUnless(has_browser(), "Playwright is not installed")
class Panel(TeamTest):
    def setUp(self):
        super().setUp()
        for name in ("ensure_supervisor", "_go_on"):  # Nothing runs: each test says how things are.
            patch = mock.patch.object(Session, name, lambda s: False)
            patch.start()
            self.addCleanup(patch.stop)
        self.hub = web.Hub(self.session)
        self.addCleanup(self.hub.close)
        server = web.Server(("127.0.0.1", 0), web.handler(self.hub))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port, self.id = server.server_port, projects.ident(self.repo)

    def browse(self, script: str, *, width: int = 1440):
        code = PAGE.replace("WIDTH", str(width)).replace("URL", json.dumps(f"http://127.0.0.1:{self.port}/#k={self.hub.ticket()}/{self.id}")).replace("SCRIPT", script)
        done = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=90)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def job(self, title: str) -> str:
        return self.session.start(title, plan=plan(task("a")))

    def finished(self, title: str = "Hecho") -> str:
        """A job in review whose branch has changes."""
        run = self.job(title)
        branch = self.store.run(run)["branch"]
        hooks.exclude_runtime_files(self.repo)
        git.run(self.repo, "checkout", "-q", "-b", branch)
        (self.repo / "guia.md").write_text("# Guía\n<img src=x onerror=alert(1)>\n", encoding="utf-8")
        (self.repo / "api.py").write_text("x = 1\n", encoding="utf-8")
        git.commit_all(self.repo, "trabajo")
        git.run(self.repo, "checkout", "-q", "main")
        self.store.update("tasks", self.store.find_task(run, "a")["id"], status="done")
        self.store.update("runs", run, status="review")
        return run

    def test_a_job_that_waits_says_so_and_the_queue_can_be_changed(self):
        self.job("Abierto")
        second = self.job("Segundo")
        got = self.browse("""
  await page.click('#add-work');
  await page.fill('#goal', 'Tercero');
  await page.click('.new button.ink');
  await said('En cola');
  const toast = await page.innerText('#toast');
  await page.waitForFunction(() => document.querySelectorAll('.queue li').length === 2);
  const open = await page.isVisible('#add-work');
  await page.click('.queue li:nth-child(2) button:first-of-type');
  await said('siguiente');
  await page.waitForFunction(() => document.querySelector('.queue .name').textContent === 'Tercero');
  await page.click('.queue li:nth-child(2) button:last-of-type');
  await said('Quitado');
  await page.waitForFunction(() => document.querySelectorAll('.queue li').length === 1);
  return { toast, open };""")
        self.assertTrue(got["open"], "the form closes when it is sent")
        self.assertNotIn("En marcha", got["toast"])
        self.assertEqual([r["title"] for r in self.store.queue()], ["Tercero"])
        self.assertEqual(self.store.run(second)["status"], "cancelled")

    def test_a_job_that_starts_at_once_does_not_say_that_it_waits(self):
        self.assertEqual(self.browse("""
  await page.fill('#goal', 'Primero');
  await page.click('.new button.ink');
  await page.waitForSelector('#toast:not([hidden])');
  return page.innerText('#toast');"""), "En marcha")

    def test_pause_go_on_stop_and_reopen(self):
        self.job("Abierto")
        self.assertTrue(self.store.claim_supervisor())
        self.browse("""
  await page.click('#pause');
  await said('En pausa');
  await page.click('#go:text("Continuar")');
  await said('Continúa');
  await page.waitForSelector('#pause');
  await page.click('#controls button:text("Parar")');
  await page.click('#controls button:text("Pulsa otra vez")');
  await page.click('#go:text("Reabrir")');
  await said('Reabierto');
  await page.waitForSelector('#pause');""")
        self.assertEqual([e for e in self.events("run") if "Nuevo" not in e], ["En pausa", "Continúa", "Cancelado. Cancelado por el usuario", "Trabajo reabierto donde estaba"])

    def test_work_without_a_supervisor_says_it_is_halted(self):
        self.job("Abierto")
        self.assertIn("Detenido", self.browse("await page.waitForSelector('#go'); return page.innerText('#work .state');"))

    def test_results_are_read_as_text(self):
        self.finished()
        got = self.browse("""
  await page.click('.files button:has-text("guia.md")');
  const guide = await page.innerText('.reader');
  await page.click('.files button:has-text("api.py")');
  await page.waitForFunction(() => document.querySelector('.reader .more'));
  const code = await page.innerText('.reader .more');
  await page.click('#diff');
  await page.waitForFunction(() => document.querySelectorAll('.reader .more').length > 2);
  return { guide, code, pictures: await page.locator('.reader img').count() };""")
        self.assertIn("<img src=x", got["guide"])
        self.assertEqual((got["code"].strip(), got["pictures"]), ("+x = 1", 0))

    def test_an_earlier_job_can_be_looked_at_and_left(self):
        old = self.finished("Antiguo")
        self.store.update("runs", old, status="merged", finished_at=1, created_at=1)
        self.job("Nuevo")
        self.assertEqual(self.browse("""
  await page.click('.past button');
  await page.waitForSelector('#back');
  await page.waitForSelector('.files li');
  const then = [await page.innerText('#work h1'), await page.locator('#controls button').count(), await page.locator('.files li').count()];
  await page.click('#back');
  await page.waitForSelector('#controls button');
  return [...then, await page.innerText('#work h1')];"""), ["Antiguo", 0, 2, "Nuevo"])

    def test_projects_are_listed_changed_and_added(self):
        for name in ("otro", "tercero"):
            root = self.tmp / name
            root.mkdir()
            git.run(root, "init", "-q", "-b", "main")
            (root / "x.txt").write_text("x")
            git.run(root, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "--allow-empty", "-qm", "inicio")
        projects.register(self.tmp / "otro")
        got = self.browse("""
  await page.click('#rail a:has-text("otro")');
  await page.waitForFunction(() => document.querySelector('#project').textContent === 'otro');
  await page.goBack();
  await page.waitForFunction(() => document.querySelector('#project').textContent === 'repo');
  await page.click('#add-project');
  await page.fill('#path', 'relativa');
  await page.click('#rail form .ink');
  await said('ruta completa');
  const kept = await page.inputValue('#path');
  await page.fill('#path', PATH);
  await page.click('#rail form .ink');
  await page.waitForFunction(() => document.querySelector('#project').textContent === 'tercero');
  return kept;""".replace("PATH", json.dumps(str(self.tmp / "tercero"))))
        self.assertEqual(got, "relativa", "a mistake does not lose what they wrote")

    def test_a_folder_that_is_gone_can_leave_the_list(self):
        root = self.tmp / "borrado"
        git.run(self.tmp, "clone", "-q", str(self.repo), str(root))
        gone = projects.register(root)
        root.rename(self.tmp / "movido")
        self.browse("""
  await page.click('#rail a:has-text("borrado")');
  await page.click('#work button:text("Quitar de la lista")');
  await said('Quitado');
  await page.waitForFunction(() => document.querySelectorAll('#rail a').length === 1);""")
        self.assertNotIn(gone, [p["id"] for p in projects.listing()])

    def test_a_phone_never_scrolls_sideways(self):
        self.finished()
        self.job("Un trabajo con un nombre bastante largo que espera su turno en la cola")
        self.session.set_size("full")
        self.assertEqual(self.browse("""
  await page.waitForSelector('.files li');
  await page.waitForSelector('#controls .level + .level');
  return page.evaluate(() => [document.documentElement.scrollWidth,
    [...document.querySelectorAll('#controls button')].filter((b) => b.getBoundingClientRect().right > innerWidth).map((b) => b.textContent)]);""", width=390), [390, []])


if __name__ == "__main__":
    unittest.main()
