"""The panel's server: what it answers, whom it refuses, and that it holds several projects at once."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
import unittest
from unittest import mock
from urllib.parse import quote, urlsplit

from flock.common import git, paths
from flock.control import mail, projects, web
from flock.control.session import Session
from tests.helpers import TeamTest, plan, reply, task


def has_browser() -> bool:
    try:
        return subprocess.run(["node", "-e", "require('playwright').chromium.launch().then(b => b.close())"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class Web(TeamTest):
    def setUp(self):
        super().setUp()
        self.hub = web.Hub(self.session)
        self.addCleanup(self.hub.close)
        self.port, self.id = self.open(web.handler(self.hub)), projects.ident(self.repo)
        self.hub.trial = self.open(web.trial_handler(self.hub))

    def open(self, make) -> int:
        server = web.Server(("127.0.0.1", 0), make)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def call(self, path, body=None, *, token=True, host=None, port=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=30)
        headers = {**({"X-Flock-Token": self.hub.token} if token else {}), **({"Host": host} if host else {})}
        conn.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, data if raw or not data.startswith(b"{") else json.loads(data)

    def act(self, action, *, id=None, **more):
        return self.call("/api/action", {"action": action, "id": id or self.id, **more})

    def second(self) -> Session:
        root = self.tmp / "otro"
        root.mkdir()
        git.run(root, "init", "-q", "-b", "main")
        git.run(root, "config", "user.email", "test@example.com")
        git.run(root, "config", "user.name", "Test")
        (root / "x.txt").write_text("x")
        git.commit_all(root, "inicio")
        other = Session(root)
        self.addCleanup(other.close)
        projects.register(root)
        return other

    def test_refuses_other_sites(self):
        self.assertEqual(self.call("/api/overview", token=False)[0], 403)
        self.assertEqual(self.call("/api/action", {"action": "stop", "id": self.id}, token=False)[0], 403)
        self.assertEqual(self.call("/", host="evil.example:80")[0], 403)
        self.assertEqual(self.call("/../flock/cli.py")[0], 404)
        self.assertEqual(self.call("/api/nada")[0], 404)

    def test_the_page_gives_nothing_to_who_only_connects(self):
        """Another user of the computer, or an agent with network, can connect to the port too."""
        self.assertNotIn(self.hub.token.encode(), self.call("/", token=False, raw=True)[1])
        self.assertEqual(self.enter("inventado")[0], 403)
        self.assertEqual(self.call("/api/action", {"action": "ticket"}, token=False)[0], 403)
        ticket = self.call("/api/action", {"action": "ticket"})[1]["ticket"]
        self.assertEqual(self.enter(ticket, host="evil.example")[0], 403)
        self.assertEqual(self.enter(ticket), (200, {"token": self.hub.token}))
        self.assertEqual(self.enter(ticket)[0], 403, "it works once")

    def enter(self, ticket: str, host: str = "127.0.0.1"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("POST", "/api/enter", b"", {"X-Flock-Ticket": ticket, "Host": host})
        response = conn.getresponse()
        self.addCleanup(conn.close)
        return response.status, json.loads(response.read())

    def test_opening_it_again_asks_the_open_panel_for_a_ticket(self):
        opened, port = [], []
        with mock.patch.object(web.webbrowser, "open", opened.append), mock.patch.object(web.Server, "serve_forever", lambda s: port.append(s.server_port) or time.sleep(3)), \
                mock.patch.object(web.Hub, "keep_quota_fresh", lambda s: None), mock.patch("builtins.print"):
            first = threading.Thread(target=web.serve, args=(self.session,), kwargs={"port": 9390})
            first.start()
            file = paths.user_home() / "panel.json"
            self.wait(lambda: file.is_file() and opened, what="panel.json")
            saved = json.loads(file.read_text(encoding="utf-8"))
            if os.name != "nt":
                self.assertEqual(file.stat().st_mode & 0o077, 0, "nobody else reads the token")
            first.join()
        self.assertRegex(opened[0], f"/#k=[\\w-]+/{self.id}$")
        self.assertNotIn(saved["token"], opened[0], "every user can see the arguments of the browser")
        file.write_text(json.dumps({"url": f"http://127.0.0.1:{self.port}", "pid": os.getpid(), "token": self.hub.token}), encoding="utf-8")
        with mock.patch.object(web.webbrowser, "open", opened.append), mock.patch("builtins.print"), \
                mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "no_proxy": ""}):  # The token never goes through a proxy.
            web.serve(self.session)
        self.assertEqual(self.enter(opened[1].partition("#k=")[2].partition("/")[0])[0], 200)

    def test_every_request_gets_an_answer(self):
        """A POST to a wrong address used to hang until the browser gave up."""
        self.assertEqual(self.call("/otra", {"action": "stop"})[0], 404)
        self.assertEqual(self.call("/api/action", {"action": "send", "id": self.id, "text": "x" * 300_000})[0], 413)
        for body in ({"action": "vuela", "id": self.id}, {"action": "start", "id": self.id}, {"action": "stop", "id": "noexiste"}, {"action": "stop"}, []):
            self.assertEqual(self.call("/api/action", body)[0], 400, body)

    def test_requests_that_no_browser_makes(self):
        for size in ("-1", "x", "1e3", "\u00b2"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            conn.putrequest("POST", "/api/action")
            conn.putheader("Content-Length", size.encode("latin-1"))
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 400, "a negative one waited for ever")
            conn.close()
        for body in ({"action": "level", "id": self.id, "level": ["L1"]}, {"action": "change", "id": self.id, "key": {}}, {"action": ["stop"], "id": self.id}):
            self.assertEqual(self.call("/api/action", body)[0], 400, body)
        self.assertEqual(self.call(f"/{self.hub.secret}/{self.id}/r/1/%00.html", port=self.hub.trial, token=False)[0], 404)

    def test_state_and_actions(self):
        self.agents({"match": "Goal:", "reply": plan(task("a", scope=["a.md"]))}, {"match": "Task: a", "write": {"a.md": "# Hola"}, "reply": reply()})
        self.start_engine()
        self.assertEqual(self.act("start", goal="algo")[0], 200)
        question = self.question("plan")
        self.assertEqual(self.act("change", key="a", difficulty="advanced")[0], 200)
        self.assertIn("general avanzado", self.question("plan")["text"])
        self.assertEqual(self.act("change", key="a", kind="otro")[0], 400)
        self.assertEqual(self.act("answer", question=question["id"], text="aprobar")[0], 200)
        self.question("merge")
        state = self.call(f"/api/flow?id={self.id}")[1]
        self.assertEqual(state["kinds"]["docs"], "Documentación")
        self.assertEqual({s["kind"] for s in state["tasks"][0]["lane"]}, {"turn", "check"})
        self.assertEqual(self.act("level", level="L9")[0], 400)
        found = self.call(f"/api/results?id={self.id}")[1]
        self.assertEqual((found["documents"], found["files"][0]["added"]), (["a.md"], 1))
        self.assertEqual(self.call(f"/api/file?id={self.id}&name=a.md")[1]["text"], "# Hola")
        self.assertIn("+# Hola", self.call(f"/api/diff?id={self.id}")[1]["text"])
        self.assertIn("turn.completed", self.call(f"/api/log?id={self.id}&task=a")[1]["text"])
        for bad in ("file?name=../../secreto", "file?name=README.md", "log?task=../plan", "picture?path=../../x.png"):
            self.assertEqual(self.call(f"/api/{bad}&id={self.id}")[0], 400, bad)
        self.assertEqual(self.act("start", goal="otra cosa")[1]["queued"], True)
        self.assertEqual(self.call(f"/api/flow?id={self.id}")[1]["queue"][0]["title"], "otra cosa")
        self.session.queued(self.store.queue()[0]["id"], "remove")
        self.session.stop()

    def test_one_panel_for_every_project(self):
        other = self.second()
        run = other.start("Segundo", plan=plan(task("b")))
        mail.ask_human(other.store, run_id=run, kind="worker", text="¿Azul?", options=["sí"])
        gone = self.tmp / "borrado"
        shutil.copytree(self.repo, gone)
        projects.register(gone)
        os.rename(gone, self.tmp / "movido")
        broken = self.second_broken()
        flows = {f["name"]: f for f in self.call("/api/overview")[1]["flows"]}
        self.assertEqual(set(flows), {"repo", "otro", "borrado", "roto"})
        self.assertEqual((flows["otro"]["run"]["title"], flows["otro"]["questions"][0]["text"], flows["otro"]["tasks"]), ("Segundo", "¿Azul?", {"pending": 1}))
        self.assertIsNone(flows["repo"]["run"])
        self.assertFalse(flows["borrado"]["here"])
        self.assertTrue(flows["roto"]["error"], "it says what is wrong and the rest are still there")
        self.assertEqual(self.act("pause", id=flows["otro"]["id"])[0], 200)
        self.assertEqual(other.store.last_run()["status"], "paused")
        self.assertIsNone(self.store.last_run(), "only the project that was named")
        self.assertEqual(self.act("forget", id=flows["borrado"]["id"])[0], 200)
        self.assertNotIn("borrado", [p["name"] for p in projects.listing()])
        self.assertTrue(broken.is_dir())
        other.stop()

    def second_broken(self) -> Path:
        root = self.tmp / "roto"
        shutil.copytree(self.repo, root)
        (root / "flock.toml").write_text("esto no [", encoding="utf-8")
        projects.register(root)
        return root

    def test_a_folder_is_added_only_if_it_is_a_project(self):
        (self.tmp / "vacía").mkdir()
        for bad in ("relativa", str(self.tmp / "no-existe"), str(self.tmp / "vacía")):
            self.assertEqual(self.call("/api/action", {"action": "add", "path": bad})[0], 400, bad)
        self.assertEqual(self.call("/api/action", {"action": "add", "path": f'"{self.repo}"'})[1]["id"], self.id)

    def test_prototypes_live_on_another_site(self):
        """Their code is an agent's: it may not read the token, nor reach any other file."""
        run = self.session.start("x", plan=plan(task("a")))
        folder = paths.state_dir(self.repo) / "runs" / run / "packs" / "prototypes" / "1-sol"
        folder.mkdir(parents=True)
        (folder / "index.html").write_text("<h1>sol</h1>", encoding="utf-8")
        (folder / "DESIGN.md").write_text("notas", encoding="utf-8")
        self.store.meta(f"direction:{run}", json.dumps({"options": ["1. sol", "2. mar"], "prototypes": {"1": str(folder)}}))
        [trial] = self.call(f"/api/flow?id={self.id}")[1]["trials"]
        url = urlsplit(trial["url"])
        self.assertEqual((trial["name"], url.port), ("sol", self.hub.trial))
        self.assertNotEqual(url.port, self.port)
        self.assertEqual(self.call(url.path, port=self.hub.trial, token=False, raw=True), (200, b"<h1>sol</h1>"))
        base = url.path.rsplit("/", 1)[0]
        for bad in (f"{base}/DESIGN.md", f"{base}/{quote('../../../../flock.db', safe='')}", url.path.replace(self.hub.secret, "x"), base.rsplit("/", 1)[0] + "/2/index.html", "/", "/api/overview"):
            self.assertEqual(self.call(bad, port=self.hub.trial, token=False)[0], 404, bad)
        self.assertEqual(self.call(url.path, port=self.hub.trial, host="evil.example")[0], 404)
        self.session.stop()

    def test_the_panel_that_is_open_is_found(self):
        self.assertIsNone(web.running())
        file = paths.user_home() / "panel.json"
        file.write_text(json.dumps({"url": f"http://127.0.0.1:{self.port}", "pid": os.getpid()}))
        self.assertEqual(web.running(), f"http://127.0.0.1:{self.port}")
        file.write_text(json.dumps({"url": "http://127.0.0.1:9", "pid": os.getpid()}))
        self.assertIsNone(web.running(), "a port that no longer answers")

    def browse(self, script: str, *, width: int = 1200) -> dict:
        """Open the panel of this project in a real browser. `script` uses `page` and returns what to check."""
        code = """const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: WIDTH, height: 800 } })).newPage();
  page.setDefaultTimeout(10000);
  await page.goto(URL);
  const got = await (async () => { SCRIPT })();
  await browser.close();
  console.log(JSON.stringify(got));
})().catch((error) => { console.error(error); process.exit(1); });"""
        for name, value in {"WIDTH": str(width), "URL": json.dumps(f"http://127.0.0.1:{self.port}/#k={self.hub.ticket()}/{self.id}"), "SCRIPT": script}.items():
            code = code.replace(name, value)
        done = subprocess.run(["node", "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=90)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def working(self) -> None:
        """A job with an agent at work. Nothing runs."""
        run = self.session.start("x", plan=plan(task("a")))
        self.addCleanup(self.session.stop)
        self.store.update("tasks", self.store.find_task(run, "a")["id"], status="running", step="uno", started_at=time.time())
        patch = mock.patch.object(Session, "ensure_supervisor", lambda s: False)
        patch.start()
        self.addCleanup(patch.stop)

    @unittest.skipUnless(has_browser(), "Playwright is not installed")
    def test_urgent_stays_marked_while_the_agent_works(self):
        self.working()
        threading.Timer(4, lambda: self.store.execute("UPDATE tasks SET step='dos'")).start()
        got = self.browse("""
  await page.click('#task-a');
  await page.check('#talk-a-urgent');
  await page.fill('#talk-a', 'para');
  await page.waitForFunction(() => document.querySelector('#task-a .doing').textContent.includes('dos'));
  const kept = await page.isChecked('#talk-a-urgent');
  await page.click('.talk button');
  await page.waitForSelector('#toast:not([hidden])');
  return { kept };""")
        self.assertTrue(got["kept"])
        self.assertEqual([m["urgent"] for m in self.store.all("SELECT urgent FROM messages WHERE recipient='a'")], [1])

    @unittest.skipUnless(has_browser(), "Playwright is not installed")
    def test_a_message_that_was_sent_leaves_the_box_empty(self):
        self.working()
        got = self.browse("""
  await page.click('#task-a');
  await page.check('#talk-a-urgent');
  await page.fill('#talk-a', 'usa euros');
  await page.click('.talk button');
  await page.waitForSelector('#toast:not([hidden])');
  await page.waitForTimeout(1500);
  return { text: await page.inputValue('#talk-a'), urgent: await page.isChecked('#talk-a-urgent') };""")
        self.assertEqual(got, {"text": "", "urgent": False})

    @unittest.skipUnless(has_browser(), "Playwright is not installed")
    def test_every_button_fits_in_a_phone(self):
        self.working()
        self.session.set_size("full")
        self.assertEqual(self.browse("""
  await page.waitForSelector('#controls button');
  return page.$$eval('button', (all) => all.filter((b) => b.getBoundingClientRect().right > innerWidth).map((b) => b.textContent));""", width=390), [])

    @unittest.skipUnless(has_browser(), "Playwright is not installed")
    def test_a_browser_keeps_its_permission(self):
        got = self.browse("""
  const named = (p) => p.waitForFunction(() => document.querySelector('#project').textContent === 'repo');
  await named(page);
  const clean = !page.url().includes('k=');
  await page.reload();
  await named(page);
  const tab = await page.context().newPage();
  await tab.goto(new URL('/', page.url()).href);
  await named(tab);
  const stranger = await (await browser.newContext()).newPage();
  await stranger.goto(page.url());
  await stranger.waitForSelector('#work h1');
  const refused = await stranger.innerText('#work');
  await stranger.goto(FRESH);
  await named(stranger);
  return { clean, refused };""".replace("FRESH", json.dumps(f"http://127.0.0.1:{self.port}/#k={self.hub.ticket()}/{self.id}")))
        self.assertTrue(got["clean"], "the ticket does not stay in the address nor in the history")
        self.assertIn("flk dashboard", got["refused"])

    @unittest.skipUnless(has_browser(), "Playwright is not installed")
    def test_another_address_shows_another_project(self):
        other = projects.register(self.second().root)
        self.assertEqual(self.browse("""
  await page.waitForFunction(() => document.querySelector('#project').textContent === 'repo');
  await page.evaluate(() => { location.hash = '#/OTHER'; });
  await page.waitForTimeout(2500);
  const there = await page.innerText('#project');
  await page.goBack();
  await page.waitForTimeout(2500);
  return [there, await page.innerText('#project')];""".replace("OTHER", other)), ["otro", "repo"])

    @unittest.skipUnless(os.name == "nt", "Windows shares ports by default")
    def test_a_busy_port_is_never_shared(self):
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", 0))
            other.listen()
            with self.assertRaises(OSError):
                web.Server(other.getsockname(), web.handler(self.hub))


if __name__ == "__main__":
    unittest.main()
