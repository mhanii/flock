"""Orders with wrong input: said in words, in Spanish, with what to do next, and never half done."""
from __future__ import annotations

import contextlib
import io
import json
import os
from unittest import mock

from flock import cli
from flock.control import mail
from flock.control.session import Session
from tests.helpers import TeamTest


class OrdersCase(TeamTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        for target, name in ((Session, "ensure_supervisor"), (cli.ui, "interactive")):
            patch = mock.patch.object(target, name, lambda *a: False)
            patch.start()
            self.addCleanup(patch.stop)

    def flk(self, *args: str, code: int = 0, stdin: str = "") -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), mock.patch("sys.stdin", io.StringIO(stdin)):
            try:
                got = cli.main(list(args))
            except SystemExit as exc:
                got = exc.code
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def open_job(self) -> str:
        return self.session.start("algo", plan={"summary": "x", "tasks": [{"key": "api", "what": "a"}, {"key": "web", "what": "b", "scope": ["w"]}]})



class WrongOrders(OrdersCase):
    def test_argparse_speaks_spanish_and_suggests(self):
        for args, said in ((["mergee"], "¿Querías decir merge?"), (["xyzw"], "no existe la orden 'xyzw'"), (["run", "x", "--budjet", "3"], "flk run: sobra --budjet 3. ¿Querías decir --budget?"),
                           (["run", "una", "web"], "va entre comillas"), (["cancel"], "falta: agente"), (["level", "L9"], "Puede ser: L0, L1, L2, L3"),
                           (["run", "x", "--budget"], "--budget: falta su valor"), (["run", "x", "--budget", "poco"], "escribe un número")):
            with self.subTest(args):
                text = self.flk(*args, code=2)
                self.assertIn(said, text)
                self.assertIn("Ayuda: flk", text)
                self.assertNotIn("choose from", text)
        for order in ("run", "queue"):
            text = self.flk(order, "--help")
            for english in ("usage", "positional", "options:", "show this"):
                self.assertNotIn(english, text)

    def test_a_task_by_hand_is_checked_before_it_is_accepted(self):
        wrong = ((["--route", "nadie/x"], "No entiendo 'nadie/x'"), (["--role", "jefa"], "No existe el rol 'jefa'. Hay:"), (["--pack", "nada"], "El pack 'nada' no está activado"),
                 (["--verify", 'npm "test'], "faltan unas comillas"), (["--verify", "a && b"], "necesita un shell"), (["--verify", ""], "comando vacío"))
        for args, said in wrong:
            for order in (["spawn", "n1", "x"], ["run", "x", "--single"]):
                if args[0] != "--route" or order[0] == "spawn":
                    with self.subTest(order + args):
                        self.assertIn(said, self.flk(*order, *args, code=1))
        for args, said in ((["--after", "nope"], "No puede esperar a 'nope'"), (["--scope", "../x"], "no es una ruta de dentro del proyecto"), (["--scope", "/etc"], "de dentro")):
            self.assertIn(said, self.flk("spawn", "n1", "x", *args, code=1))
        self.assertIn("Falta su nombre", self.flk("spawn", "", "x", code=1))
        self.assertIsNone(self.store.last_run())
        self.open_job()
        self.assertIn("Falta su nombre", self.flk("spawn", "n1", " ", code=1))
        self.flk("spawn", "n1", "x", "--after", "API", "--route", "uno/mock")
        self.assertIn("human-task en marcha", self.flk("spawn", "human", "x"))
        self.assertEqual(self.store.find_task(self.store.active_run()["id"], "n1")["depends_on"], ["api"])

    def test_run_refuses_what_it_would_ignore_or_break_with(self):
        for args, said in ((["--budget", "nan"], "--budget debe ser"), (["--budget=-5"], "--budget debe ser"), (["--rounds", "0"], "del 1 al 10"), (["--kind", "datos"], "solo valen con --single"),
                           (["--verify", "npm test"], "solo valen con --single")):
            self.assertIn(said, self.flk("run", "x", *args, code=1))
        self.assertIn("Di qué quieres construir", self.flk("run", "  ", code=1))
        self.assertIsNone(self.store.last_run())

    def test_a_plan_file_with_a_wrong_shape(self):
        file = self.tmp / "plan.json"
        for text, said in (("{", "no es JSON válido (línea 1, columna 2)"), ('{"tasks": null}', "$.tasks"), ('{"tasks": 5}', "$.tasks"), ('{"tasks": ["x"]}', "$.tasks[0]"),
                           ('{"tasks": [{"key": "a", "what": null}]}', "$.tasks[0].what"), ('{"tasks": [{"key": "a", "what": "x"}, {"key": "a", "what": "y"}]}', "mismo key"),
                           ('{"tasks": [{"key": "a", "what": "x", "depends_on": ["z"]}]}', "tareas que no existen: z")):
            file.write_text(text, encoding="utf-8")
            with self.subTest(text):
                self.assertIn(said, self.flk("run", "--plan", str(file), code=1))
        self.assertIn("no existe el archivo", self.flk("run", "--plan", "", code=1))
        good = json.dumps({"summary": "Año", "tasks": [{"key": "a", "what": "x"}]})
        file.write_text(good, encoding="utf-8-sig")  # As Notepad and PowerShell write it.
        self.flk("run", "--plan", str(file), "--detach", "--no-gui")
        self.flk("run", "--plan", "-", "--detach", stdin=good)
        self.assertEqual(len(self.store.queue()), 1)

    def test_an_agent_that_is_not_there(self):
        self.assertIn("No hay ningún trabajo abierto", self.flk("cancel", "api", code=1))
        run = self.open_job()
        for order in (["cancel", "ap"], ["logs", "ap"], ["diff", "ap"], ["change", "ap", "--kind", "datos"], ["timer", "1h", "x", "--to", "ap"]):
            self.assertIn("No existe 'ap'. Agentes: api, web", self.flk(*order, code=1))
        self.assertIn("todavía no tiene registros", self.flk("logs", "API", code=1))
        self.assertIn("Di qué cambia", self.flk("change", "web", code=1))
        self.store.update("tasks", self.store.find_task(run, "web")["id"], status="done")
        self.assertIn("ya había terminado", self.flk("cancel", "web", code=1))
        self.assertEqual(self.store.find_task(run, "web")["status"], "done")
        self.assertIn(f"No existe el trabajo 'nope'. Los últimos: {run}", self.flk("view", "--run", "nope", code=1))

    def test_an_answer_goes_only_to_what_was_asked(self):
        run = self.open_job()
        asked = mail.ask_human(self.store, run_id=run, kind="ask", text="¿Azul?", options=["Sí", "No"])
        self.assertIn("Falta la respuesta", self.flk("answer", code=1))
        self.assertIn("no hay ninguna alerta", self.flk("ack", code=1).lower())
        self.assertIn("m-zzzz no existe", self.flk("answer", "m-zzzz", "sí", code=1))
        self.assertEqual(len(mail.open_questions(self.store)), 1)
        self.assertIn("Respondido", self.flk("answer", str(asked), "1"))

    def test_timers(self):
        self.assertIn("un año como máximo", self.flk("timer", "99999999999d", "x", code=1))
        self.assertIn("Falta el texto", self.flk("timer", "1h", "  ", code=1))
        self.assertIn("Falta decir cuál", self.flk("timer", "cancel", code=1))
        self.assertIn("No existe el temporizador", self.flk("timer", "cancel", "nada", code=1))
        self.assertFalse(self.store.has_timers())
        self.flk("timer", "1h", "mira esto")
        self.flk("timer", "cancel", "all")
