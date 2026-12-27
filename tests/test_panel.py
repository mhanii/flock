"""The panel in a real browser, against its real server. Skipped where there is no Playwright."""
from __future__ import annotations

import json
import subprocess
import threading
import unittest
from unittest import mock

from flock.common import git
from flock.control import mail, projects, web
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
        code = PAGE.replace("WIDTH", str(width)).replace("URL", json.dumps(f"http://127.0.0.1:{self.port}/#/{self.id}")).replace("SCRIPT", script)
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

    def test_a_postponed_merge_says_how_to_do_it(self):
        run = self.finished()
        mail.ask_human(self.store, run_id=run, kind="merge", text="Listo", options=["fusionar", "ahora no", ""])
        got = self.browse("""
  const options = await page.locator('.need .row button').count();
  await page.click('.need button:text("Ahora no")');
  await said('Respondido');
  await page.waitForSelector('#work .result');
  return [options, await page.innerText('#work')];""")
        self.assertEqual(got[0], 2, "an empty option is not a button")
        self.assertIn("flk merge", got[1])

    def test_what_is_written_for_a_task_survives_and_goes_once(self):
        run = self.job("Abierto")
        self.store.update("tasks", self.store.find_task(run, "a")["id"], status="running", started_at=1, step="uno")
        self.store.add_task(run, {**task("b"), "title": "Rota"})
        self.store.update("tasks", self.store.find_task(run, "b")["id"], status="failed", reason="No pudo")
        got = self.browse("""
  await page.click('#task-b');
  const forms = await page.locator('.detail form').count();
  await page.click('#task-a');
  await page.fill('#talk-a', 'cambia el título');
  await page.check('#talk-a-urgent');
  await page.click('#controls button:text("L3")');
  await page.waitForSelector('#controls button[aria-pressed="true"]:text("L3")');
  const kept = [await page.inputValue('#talk-a'), await page.isChecked('#talk-a-urgent')];
  await page.dblclick('.talk button');
  await said('Interrumpido');
  await page.waitForFunction(() => !document.querySelector('#talk-a').value);
  return [forms, ...kept, await page.inputValue('#talk-a'), await page.isChecked('#talk-a-urgent')];""")
        self.assertEqual(got, [0, "cambia el título", True, "", False])
        sent = self.store.all("SELECT text, urgent FROM messages WHERE recipient='a'")
        self.assertEqual([(m["text"], m["urgent"]) for m in sent], [("cambia el título", 1)])

    def test_a_double_click_does_one_thing(self):
        self.job("Abierto")
        for title in ("Uno", "Dos", "Tres"):
            self.job(title)
        self.assertTrue(self.store.claim_supervisor())
        self.browse("""
  await page.dblclick('.queue li:first-child button:last-of-type');
  await page.waitForFunction(() => document.querySelectorAll('.queue li').length === 2);
  await page.dblclick('#pause');
  await said('En pausa');
  await page.waitForTimeout(300);
  await page.waitForSelector('#go');""")
        self.assertEqual([r["title"] for r in self.store.queue()], ["Dos", "Tres"])
        self.assertEqual(self.store.last_run()["status"], "paused")

    def test_nothing_goes_from_one_project_to_another(self):
        root = self.tmp / "otro"
        git.run(self.tmp, "clone", "-q", str(self.repo), str(root))
        other = Session(root)
        self.addCleanup(other.close)
        projects.register(root)
        self.finished("Aquí")
        other.start("Allí", plan=plan(task("a")))
        got = self.browse("""
  await page.click('#add-work');
  await page.fill('#goal', 'para el primero');
  await page.click('#stop');
  await page.waitForSelector('#stop:text("Pulsa otra vez")');
  await page.click('#rail a:has-text("otro")');
  await page.waitForSelector('#work h1:text("Allí")');
  await page.click('#stop');
  await page.click('#add-work');
  const there = await page.inputValue('#goal');
  await page.goBack();
  await page.waitForSelector('#work h1:text("Aquí")');
  await page.click('#add-work');
  return [there, await page.inputValue('#goal')];""")
        self.assertEqual(got, ["", "para el primero"])
        self.assertEqual((self.store.last_run()["status"], other.store.last_run()["status"]), ("review", "running"))

    def test_a_lost_connection_is_said_while_it_lasts(self):
        self.job("Abierto")
        got = self.browse("""
  await page.waitForSelector('#work .task');
  await page.click('#add-work');
  await page.fill('#goal', 'escrito antes');
  await page.route('**/api/**', (route) => route.abort());
  await page.waitForSelector('#notice:not([hidden])');
  const lost = await page.innerText('#notice');
  await page.click('.new button.ink');
  await said('No se ha enviado nada');
  await page.unroute('**/api/**');
  await page.waitForSelector('#notice', { state: 'hidden' });
  return [lost, await page.inputValue('#goal')];""")
        self.assertIn("Sin conexión", got[0])
        self.assertEqual(got[1], "escrito antes")

    def test_the_panel_goes_on_after_it_is_started_again(self):
        self.job("Abierto")
        self.browse("""
  await page.waitForSelector('#work .task');
  let once = true;
  await page.route('**/api/**', (route) => {
    const mine = once;
    once = false;
    return route.continue(mine ? { headers: { ...route.request().headers(), 'x-flock-token': 'de-antes' } } : {});
  });
  await page.click('#controls button:text("L0")');
  await page.waitForSelector('#controls button[aria-pressed="true"]:text("L0")');
  if (await page.isVisible('#notice')) throw new Error(await page.innerText('#notice'));""")
        self.assertEqual(self.store.last_run()["level"], "L0")

    def test_the_keyboard_keeps_its_place(self):
        run = self.job("Abierto")
        mail.ask_human(self.store, run_id=run, kind="worker", text="¿Azul?", options=["sí", "no"], sender="a")
        self.assertEqual(self.browse("""
  await page.focus('#controls button:text("L3")');
  await page.keyboard.press('Enter');
  await page.waitForSelector('#controls button[aria-pressed="true"]:text("L3")');
  const level = await page.evaluate(() => document.activeElement.textContent);
  await page.focus('.need .row button');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.need', { state: 'detached' });
  return [level, await page.evaluate(() => document.activeElement.tagName)];"""), ["L3", "H1"])

    def test_long_names_fit(self):
        run = self.job("migraciondelsistemadefacturacion" * 8)
        self.store.update("runs", run, title="migraciondelsistemadefacturacion" * 8)
        mail.ask_human(self.store, run_id=run, kind="worker", text="x" * 400, options=["y" * 300, "no"], sender="a")
        self.session.set_size("full")
        for width in (360, 760, 1100, 1440):
            with self.subTest(width=width):
                self.assertEqual(self.browse("""
  await page.waitForSelector('.need .row button');
  await page.click('#task-a');
  return page.evaluate(() => [document.documentElement.scrollWidth - innerWidth,
    [...document.querySelectorAll('button')].filter((b) => b.scrollWidth > b.clientWidth + 1 || b.getBoundingClientRect().right > innerWidth).map((b) => b.textContent.slice(0, 20))]);""",
                    width=width), [0, []])

    def test_the_form_only_promises_a_plan_when_it_will_ask(self):
        for level, asks in (("L1", True), ("L3", False)):
            self.hub.config["autonomy"]["level"] = level
            with self.subTest(level=level):
                self.assertEqual("verás el plan" in self.browse("return page.innerText('.new');"), asks)

    def test_a_queue_without_anybody_can_be_started(self):
        first = self.job("Hecho")
        self.job("Espera")
        self.store.update("runs", first, status="merged")
        self.browse("await page.click('#go-queue'); await said('Empieza');")


if __name__ == "__main__":
    unittest.main()
