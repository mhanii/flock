# El panel de Flock

## Qué es Flock
Una aplicación que ejecuta un orquestador con un único propósito: llevar un objetivo hasta un resultado comprobado. La persona escribe qué quiere; Flock lo
divide en tareas, las reparte entre agentes de programación de las suscripciones que ya tiene (Codex, Antigravity, Claude…), los coordina, comprueba lo que
hacen con código y se lo enseña. Trabaja solo y se para cuando necesita una decisión. Cada proyecto es una carpeta con su propio Flock, y puede haber
muchos a la vez, cada uno a lo suyo: una web, una API, un informe, unos datos, un trabajo en LaTeX.

## Qué es el panel
**Es únicamente un panel.** No es una web que presente Flock, ni un editor, ni un chat. Está abierto en una esquina de la pantalla durante horas, y la persona
lo mira un segundo entre otras cosas. Ese segundo tiene que bastar para saber si todo va bien o si alguien la necesita. Cuando la necesita, decide allí
mismo y sigue con lo suyo.

Quien lo usa programa o estudia, no quiere aprender una herramienta y tiene varios trabajos en marcha a la vez.

## Lo que tiene que resolver, por orden de importancia
1. **De un vistazo:** qué Flocks hay, cómo va cada uno y **cuál me necesita**. Lo que espera a la persona destaca sobre todo lo demás; lo que va bien, está tranquilo.
2. **Decidir:** aprobar un plan, elegir entre prototipos viéndolos y probándolos, responder a la pregunta de un agente, revisar una entrega, fusionar,
   confirmar una alerta. Con las opciones a un clic y siempre con la posibilidad de escribir otra cosa.
3. **Entrar en uno:** qué hace cada agente ahora, cuánto lleva, qué se ha comprobado, qué falló y por qué, y el resultado, sea el que sea.
4. **Empezar** otro trabajo en cualquier proyecto. Si ya hay uno abierto, espera en cola; la cola se puede reordenar y quitar.
5. **Vigilar la cuota** de las cuentas, que es común a todos los Flocks, y saber cuándo vuelve la que se ha acabado.
6. Pausar, continuar, cancelar y reabrir. Cambiar la autonomía. Escribir a un agente, y si urge, interrumpirlo.

Sirve igual para cualquier trabajo. Nada en él supone que se está haciendo una web: el resultado puede ser código, un documento, imágenes, datos o
prototipos, y solo se enseña lo que hay.

## Situaciones que debe aguantar
Ningún proyecto. Uno. Doce. Tres preguntas a la vez en proyectos distintos. Todas las cuentas agotadas. Un trabajo en pausa, uno fallido, uno terminado
ayer, uno con dos en cola. Una carpeta que ya no existe. Un nombre de proyecto de 80 letras y un objetivo de tres párrafos. Un agente que lleva cuarenta
minutos. El panel sin conexión con Flock.

## Cómo se siente
Preciso, sereno y rápido, con carácter propio. Que apetezca tenerlo abierto. El movimiento solo explica lo que cambia: algo empieza, algo termina, alguien te
necesita. Funciona en claro y en oscuro, siguiendo al sistema. No es una web de marketing, ni un tablero lleno de tarjetas iguales con numeritos, ni una
terminal. Las palabras son cortas, en español de España y sin jerga: «te espera a ti», no «waiting_human».

La marca es `dashboard/mark.svg` y se conserva. El diseño actual no es una referencia: se rehace entero.

## Condiciones técnicas
- Solo `dashboard/index.html`, `dashboard/app.css` y `dashboard/app.js`: HTML, CSS y JavaScript sin dependencias, sin compilar y sin nada de internet.
- La seguridad no se toca. El servidor (`flock/control/web.py`) no cambia. La política de contenido prohíbe estilos y scripts en línea: los estilos dinámicos se
  ponen con `element.style` desde JavaScript. Todo texto que venga de los datos se inserta como texto, nunca como HTML.
- `flk dashboard` abre `/#k=TICKET/PROYECTO`. `POST /api/enter` con la cabecera `X-Flock-Ticket` cambia el ticket, que sirve una vez, por el token. El token
  se guarda en el navegador y va en la cabecera `X-Flock-Token` de las demás peticiones a `/api/`. La página nunca lo lleva escrito.
- Fuentes disponibles sin internet: `/fonts/schibsted-grotesk-latin-wght-normal.woff2` y `/fonts/jetbrains-mono-latin-wght-normal.woff2`. No se pueden añadir otras.
- Se actualiza cada segundo y pico sin parpadeos, sin perder lo que la persona está escribiendo, el foco ni la posición. Con la pestaña oculta no pregunta.
- Teclado completo, 390 px de ancho, contraste, y zonas `aria-live` solo para lo que la persona necesita saber.
- Cada proyecto tiene su dirección, `#/<id>`, y atrás y adelante funcionan.

## Datos
`GET /api/overview`: `{now, flows, quota, levels, level}`. Cada elemento de `flows`:
`{id, name, path, here, error, moved_at, supervisor, queue, tasks: {estado: cuántas}, working: [{key, title, status, step, account, model, started_at}],
questions: [{id, kind, type, sender, text, options, created_at}], last: {ts, kind, text}, spent, run: {id, title, status, level, created_at, finished_at, base_branch} | null}`.
`here` es falso si la carpeta no está. `quota` es común: una entrada por cuenta con `account, enabled, windows: [{pool, window, used_pct, resets_at, stale}], breakers, error, max_parallel`.

`GET /api/flow?id=ID[&run=RUN]`: el trabajo entero. `run, tasks, questions, queue, history, trials, events, spent, supervisor, now` y `kinds`, los tipos de trabajo del proyecto: `{nombre: título}`. Cada tarea trae
`key, title, what, kind, difficulty, status, reason, step, summary, account, model, attempt, scope, depends_on, verify, usage, gates, started_at` y `lane`, sus tramos:
`[{kind: "turn" | "check", start, end, outcome}]`. `trials` son los prototipos que se pueden probar: `{choice, name, chosen, url}`; se abren en otra pestaña o en un `iframe`.

`GET /api/results?id=&run=`: `{summary, files: [{name, added, removed, document}], documents, pictures: [{task, name, path}], prototypes}`. Se pide al abrirlo y
cuando cambia algo, no cada segundo.
`GET /api/diff?id=&run=[&name=]`, `/api/file?id=&run=&name=`, `/api/log?id=&run=&task=[&checks=1]`: `{text}`. `GET /api/picture?id=&run=&path=`: la imagen, que hay
que pedir con la cabecera y enseñar como `blob:`.

`POST /api/action` con `{action, id, ...}`. Devuelve `{ok}` o `{error}` con una frase para la persona:
`start {goal, level?}` (devuelve `queued`), `answer {question, text}`, `send {to, text, urgent?}`, `level {level}`, `change {key, kind?, difficulty?}`, `cancel {key}`,
`pause`, `resume`, `stop`, `first {run}`, `remove {run}`, `add {path}`, `forget`, `quota`.

Estados de un trabajo: `planning, awaiting_plan, running, review, paused, merged, done, failed, cancelled`. De una tarea: `pending, ready, running, to_check, checking,
approved, integrating, waiting_mail, waiting_human, done, failed, cancelled`. Preguntas: `plan, direction, merge, budget, worker, delivery, stalled, alert, lesson`.
Autonomía: `L0` apruebas el plan y cada entrega; `L1` el plan y la fusión; `L2` solo pregunta si algo se atasca; `L3` no pregunta hasta la fusión.

## Cómo verlo con datos
`python examples/demo.py --several --no-open --port {port}` abre un servidor con nueve proyectos simulados en situaciones difíciles, sin gastar nada.
