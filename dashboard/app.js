"use strict";
// Everything from agents is inserted as text, never as HTML.

let token = document.querySelector('meta[name="flock-token"]').content;
const $ = (id) => document.getElementById(id);
const DOING = {
  pending: "Espera a otra tarea", ready: "En cola", running: "Trabajando", to_check: "Por comprobar", checking: "Comprobando",
  approved: "Lista para integrar", integrating: "Integrando", waiting_mail: "Espera a otro agente", waiting_human: "Te espera a ti",
  done: "Terminada", failed: "Sin terminar", cancelled: "Cancelada",
};
const RUN = {
  planning: "Preparando el plan", awaiting_plan: "Plan pendiente de tu aprobación", running: "En marcha",
  review: "Listo para fusionar", paused: "En pausa", merged: "Fusionado", done: "Terminado", failed: "No terminó", cancelled: "Cancelado",
};
const LEVELS = {
  L0: "Manual: apruebas el plan y cada entrega", L1: "Colaborativo: apruebas el plan y la fusión",
  L2: "Supervisado: solo te pregunta si algo se atasca", L3: "Autónomo: no pregunta hasta la fusión",
};
const SIZES = { small: ["Pequeño", "Cambio pequeño: un agente y dos vueltas como máximo"], full: ["Completo", "Proceso completo, con todos los revisores"] };
const KINDS = { general: "General", frontend: "Frontend", backend: "Backend", data: "Datos", tests: "Pruebas", docs: "Documentación" };
const DIFFICULTY = { normal: "Normal", advanced: "Avanzado" };
const TITLES = { plan: "Aprueba el plan", direction: "Elige la dirección visual", merge: "Listo para fusionar", budget: "Presupuesto agotado", worker: "Un agente te pregunta",
  delivery: "Revisa esta entrega", stalled: "Un agente está atascado", alert: "Alerta" };
const OPEN = ["planning", "awaiting_plan", "running", "review"];
const BUSY = [...OPEN, "paused"];
const FILES = 8, JOBS = 5, LINES = 2000;  // What is shown before asking for the rest.

let state = null;
let flow = location.hash.replace("#/", "");
let selected = null;
let viewed = null;  // An earlier job. Without it, the last one.
let adding = "";  // The form that is open: "work" or "project".
const all = new Set();  // The long lists that are shown whole.
let found = { key: "", data: null, pictures: [], open: null, text: "" };  // The results on screen.
const drafts = new Map();
const drawn = new Map();

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "style") Object.assign(el.style, value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

const compact = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)} M` : n >= 1000 ? `${Math.round(n / 1000)} k` : `${n || 0}`);
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString("es", { hour: "2-digit", minute: "2-digit" });
function span(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`;
}

function toast(text) {
  const el = $("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 5000);
}

/** What stays wrong stays on screen, and only while it is true. */
function notice(text) {
  const el = $("notice");
  if (el.textContent !== text) el.textContent = text;
  el.hidden = !text;
}

async function api(path, body, again = false) {
  let response, data;
  try {
    response = await fetch(path, {
      method: body ? "POST" : "GET",
      headers: { "X-Flock-Token": token, "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(body ? 120000 : 15000),
    });
    data = await response.json();
  } catch (error) {
    const lost = !response && error.name !== "TimeoutError";
    throw Object.assign(new Error(lost ? "Sin conexión con Flock. No se ha enviado nada." : "Flock no responde. Mira si se ha hecho antes de repetirlo."), { lost });
  }
  if (response.status === 403 && !again) {  // The panel was started again: take its new token and go on, without losing what is written.
    const page = new DOMParser().parseFromString(await (await fetch("/")).text(), "text/html");
    token = page.querySelector('meta[name="flock-token"]').content;
    return api(path, body, true);
  }
  if (!response.ok) throw Object.assign(new Error(data.error || "No se pudo completar"), { status: response.status });
  return data;
}

const sending = new Set();  // Pressing twice must not do it twice.
async function act(body, done) {
  const from = flow, order = JSON.stringify([from, body.action === "answer" ? body.id : body]);
  if (sending.has(order)) return false;
  sending.add(order);
  if (body.action === "answer" && state.run?.status === "paused") done = "Respondido. Se aplicará al continuar.";
  if (body.urgent && state.tasks.find((t) => t.key === body.to)?.status !== "running") done = "Lo leerá en su próximo turno";
  try {
    const answer = await api("/api/action", { id: from, ...body, ...(body.action === "answer" ? { question: body.id, id: from } : {}) });
    if (body.action === "start" && flow === from) { drafts.delete("goal"); adding = ""; viewed = null; }
    if (done) toast(answer.queued ? "En cola: empieza solo cuando termine el trabajo abierto" : done);
    await refresh().catch(() => {});  // It is done. If the connection is lost now, the loop says so.
    return answer;
  } catch (error) {
    toast(error.message);
    return false;
  } finally {
    sending.delete(order);
  }
}

// The second click of a double click, or a key held down, would land on what the first one has put there: "Continuar" after "Pausar".
document.addEventListener("click", (e) => { if (e.detail > 1 && e.target.closest("button")) { e.preventDefault(); e.stopPropagation(); } }, true);
document.addEventListener("keydown", (e) => { if (e.repeat && ["Enter", " "].includes(e.key) && e.target.closest("button")) e.preventDefault(); });

let pressed = null;  // Replacing a button between the press and the release would lose the click.
document.addEventListener("pointerdown", (e) => { pressed = e.target.closest("button, a, label"); });
for (const end of ["pointerup", "pointercancel"]) document.addEventListener(end, () => { pressed = null; });
const OPENS = CSS.supports("selector(:open)");

/** Redraw a region only when its data changes, keeping what the person is typing. */
function draw(id, data, build) {
  const signature = JSON.stringify(data);
  if (drawn.get(id) === signature) return;
  const box = $(id);
  if (box.contains(pressed) || (OPENS && box.querySelector("select:open"))) return;  // The next round draws it.
  drawn.set(id, signature);
  const scroll = box.querySelector(".reader")?.scrollTop;
  const focus = document.activeElement && box.contains(document.activeElement) ? document.activeElement : null;
  const [name, start, end] = focus ? [focus.id, focus.selectionStart, focus.selectionEnd] : [];
  const like = () => [...box.querySelectorAll(focus.tagName)].filter((el) => !el.id && el.textContent === focus.textContent);
  const [count, place] = focus && !name ? [like().length, like().indexOf(focus)] : [];
  box.replaceChildren(...[build()].flat().filter(Boolean));
  if (scroll && box.querySelector(".reader")) box.querySelector(".reader").scrollTop = scroll;
  if (!focus) return;
  let again = name ? $(name) : like().length === count && like()[place];
  if (!again) {  // Its control has gone: stay near, on a title, where Enter does nothing.
    again = box.querySelector("h1, h2") || document.querySelector("#work h1");
    again?.setAttribute("tabindex", "-1");
  }
  again?.focus({ preventScroll: true });
  if (name && typeof start === "number" && again?.id === name) again.setSelectionRange(start, end);
}

function field(id, label, placeholder, rows = 1) {
  const el = h("textarea", { id, rows, placeholder, "aria-label": label, oninput: (e) => drafts.set(id, e.target.value) });
  el.value = drafts.get(id) || "";
  return el;
}

/** What was sent is no longer a draft, and the box must not look as if it were still to be sent. */
function forget(id) {
  drafts.delete(id);
  const el = $(id);
  if (!el) return;
  if (el.type === "checkbox") el.checked = false;
  else el.value = "";
}

// ---------------------------------------------------------------- header
function controls(run) {
  if (!run || viewed) return [];
  const go = (text, done) => h("button", { type: "button", id: "go", class: "ink", onclick: () => act({ action: "resume" }, done) }, text);
  if (run.status === "cancelled") return [go("Reabrir", "Reabierto donde estaba")];
  if (run.status === "paused") return [go("Continuar", "Continúa donde estaba"), stopper(run)];
  if (!OPEN.includes(run.status)) return [];
  return [
    h("div", { class: "level", role: "group", "aria-label": "Autonomía" }, Object.entries(LEVELS).map(([level, title]) =>
      h("button", { type: "button", title, "aria-label": `${level}. ${title}`, "aria-pressed": String(run.level === level),
        onclick: () => act({ action: "level", level }, title) }, level))),
    run.size && h("div", { class: "level", role: "group", "aria-label": "Tamaño" }, Object.entries(SIZES).map(([size, [word, title]]) =>
      h("button", { type: "button", title, "aria-label": title, "aria-pressed": String(run.size === size),
        onclick: () => act({ action: "size", size }, title) }, word))),
    halted(run, state.supervisor) ? go("Continuar", "Flock vuelve a estar en marcha")
      : h("button", { type: "button", id: "pause", title: "Nadie gasta más y nada se pierde", onclick: () => act({ action: "pause" }, "En pausa. Nada se pierde.") }, "Pausar"),
    stopper(run),
  ].filter(Boolean);
}

/** There is work to do and nobody is on it: the computer was restarted, for example. */
const halted = (run, supervisor) => ["planning", "running"].includes(run.status) && !supervisor;

let armed = null;  // The job that the next press stops.
function stop() {
  clearTimeout(stop.timer);
  const sure = armed === state.run.id;
  armed = sure ? null : state.run.id;
  if (sure) act({ action: "stop" }, "Parado. Los cambios siguen en sus ramas.");
  else stop.timer = setTimeout(() => { armed = null; render(); }, 4000);
  render();
}
const stopper = (run) => h("button", { type: "button", id: "stop", onclick: stop }, armed === run.id ? "Pulsa otra vez para parar" : "Parar");

// ---------------------------------------------------------------- work
function newWork(title) {
  const start = async (event) => {
    event.preventDefault();
    const goal = (drafts.get("goal") || "").trim();
    if (!goal) { $("goal").focus(); return; }
    if (await act({ action: "start", goal, size: drafts.get("size") || null }, "En marcha")) { forget("goal"); drafts.delete("size"); }
  };
  return h("form", { class: "new", onsubmit: start },
    h("label", { for: "goal" }, title),
    field("goal", title, "Una API de reservas con pruebas, un bot que resuma correos, una web para mi estudio…", 4),
    h("div", { class: "row" }, h("button", { class: "ink" }, "Empezar"),
      h("label", { class: "size" }, "Tamaño ", h("select", { onchange: (e) => drafts.set("size", e.target.value) },
        [["", "que lo decida Flock"], ["small", "cambio pequeño"], ["full", "proceso completo"]].map(([value, text]) =>
          h("option", { value, selected: value === (drafts.get("size") || "") || null }, text)))),
      h("span", { class: "muted" }, `Un cambio pequeño va directo a un agente. ${["L0", "L1"].includes(state.level)
        ? "En lo demás verás el plan antes de que nadie toque el código." : "En lo demás se hace antes un plan, y se empieza sin esperar tu visto bueno."}`)));
}

function need(q) {
  const id = `answer-${q.id}`;
  const alert = q.type === "blocker";
  const reply = async (text) => { if (await act({ action: "answer", id: q.id, text }, "Respondido")) forget(id); };
  const options = alert ? ["Visto"] : q.options;
  return h("section", { class: `need${alert ? " alert" : ""}`, "aria-label": TITLES[q.kind] || "Pregunta" },
    h("h2", {}, TITLES[q.kind] || "Te necesitan", q.sender !== "flock" ? `: ${q.sender}` : ""),
    h("p", { class: "text" }, q.text),
    h("div", { class: "row" }, options.filter(Boolean).map((option, n) =>
      h("button", { type: "button", id: `option-${q.id}-${n}`, class: n === 0 ? "main" : null, onclick: () => reply(option) }, option[0].toUpperCase() + option.slice(1)))),
    h("form", { onsubmit: (e) => { e.preventDefault(); const text = (drafts.get(id) || "").trim(); if (text) reply(text); } },
      field(id, "Respuesta", ["merge", "plan", "direction"].includes(q.kind) ? "O escribe qué cambiarías" : "O responde con tus palabras"),
      h("button", {}, "Enviar")));
}

const FAILED = new Set(["quota", "auth", "timeout", "unknown", "cli_missing"]);

function lane(task, run, now) {
  const from = run.created_at;
  const until = run.finished_at || now;
  const total = Math.max(60, until - from);
  const place = (a, b) => ({ left: `${(100 * (a - from)) / total}%`, width: `${(100 * Math.max(0, b - a)) / total}%` });
  const parts = [];
  let last = null;
  for (const s of task.lane) {
    if (last !== null && s.start - last > 1) parts.push(h("div", { class: "wait", style: place(last, s.start) }));
    const bad = s.kind === "turn" ? FAILED.has(s.outcome) : s.outcome === "FAIL" || s.outcome === "ABORT";
    parts.push(h("div", { class: `seg ${s.kind}${bad ? " bad" : ""}`, style: place(s.start, s.end) }));
    last = s.end;
  }
  if (task.status === "running" && task.started_at) {
    if (last !== null) parts.push(h("div", { class: "wait", style: place(last, task.started_at) }));
    parts.push(h("div", { class: "seg live", style: place(task.started_at, until) }));
  } else if (last !== null && !["done", "failed", "cancelled"].includes(task.status)) {
    parts.push(h("div", { class: `wait${task.status === "waiting_human" ? " you" : ""}`, style: place(last, until) }));
  } else if (last !== null && task.status !== "cancelled") {
    parts.push(h("div", { class: `end${task.status === "failed" ? " bad" : ""}`, style: { left: place(last, last).left } }));
  }
  return parts;
}

function axis(run, now) {
  const until = run.finished_at || now;
  const total = Math.max(60, until - run.created_at);
  // Elapsed time: a clock would show the same minute three times in a short run.
  return [0, 0.5, 1].map((f) => h("span", { class: "num", style: { left: `${100 * f}%` } }, f ? span(total * f) : clock(run.created_at)));
}

function doing(task) {
  const tone = { waiting_human: " you", done: " ok", failed: " bad" }[task.status] || "";
  const live = ["running", "checking"].includes(task.status) && task.step ? `: ${task.step}` : "";
  const retry = task.attempt > 0 && !["done", "cancelled"].includes(task.status) ? ` · intento ${task.attempt + 1}` : "";
  const text = task.status === "pending" && !task.depends_on.length ? "Sin empezar" : DOING[task.status];
  return h("span", { class: `doing${tone}`, id: `doing-${task.key}` }, `${text}${live}${retry}`);
}

function detail(task) {
  const id = `talk-${task.key}`;
  const checks = Object.entries(task.gates);
  const verdict = { PASS: "correcto", FAIL: "falló", ABORT: "bloqueado", SKIPPED: "omitido", ESCALATE: "no se pudo comprobar" };
  const early = ["pending", "ready"].includes(task.status) && !task.started_at;
  const pick = (name, field, options) => h("label", {}, name, h("select", {
    id: `${field}-${task.key}`, onchange: (e) => act({ action: "change", key: task.key, [field]: e.target.value }, "Cambiado") },
    Object.entries(options).map(([value, text]) => h("option", { value, selected: task[field] === value }, text))));
  const facts = [
    ["Trabajo", early ? null : KINDS[task.kind] + (task.difficulty === "advanced" ? " avanzado" : "")],
    ["Modelo", [task.account, task.model].filter(Boolean).join(" / ") + (task.escalated ? " (reforzado)" : "")],
    ["Archivos", task.scope.join(", ") || "todo el repositorio"],
    ["Verifica con", task.verify.map((c) => c.join(" ")).join("; ")],
    ["Comprobado", checks.map(([name, g]) => `${name} ${verdict[g.verdict]}`).join(", ")],
    ["Rol", task.role],
  ].filter(([, value]) => value);
  const send = async (event) => {
    event.preventDefault();
    const text = (drafts.get(id) || "").trim();
    if (!text) return;
    const urgent = $(`${id}-urgent`).checked;
    if (await act({ action: "send", to: task.key, text, urgent }, urgent ? "Interrumpido con tu mensaje" : "Lo leerá en su próximo turno")) { forget(id); forget(`${id}-urgent`); }
  };
  const open = OPEN.includes(state.run.status) && !["failed", "cancelled"].includes(task.status);  // Nobody would read it.
  return h("div", { class: "detail" },
    h("p", { class: "what" }, task.what),
    task.summary && h("p", {}, task.summary),
    task.reason && h("p", {}, task.reason),
    early && h("div", { class: "picks" }, pick("Tipo de trabajo", "kind", KINDS), pick("Dificultad", "difficulty", DIFFICULTY)),
    h("dl", { class: "facts" }, facts.flatMap(([name, value]) => [h("dt", {}, name), h("dd", {}, value)])),
    open && h("form", { onsubmit: send },
      h("div", { class: "talk" }, field(id, `Mensaje para ${task.key}`, `Escribe a ${task.key}`), h("button", {}, "Enviar")),
      h("div", { class: "talk-more" },
        h("label", {}, h("input", { type: "checkbox", id: `${id}-urgent`, checked: drafts.get(`${id}-urgent`),
          onchange: (e) => drafts.set(e.target.id, e.target.checked) }), "Interrumpir su turno"),
        !["done", "failed"].includes(task.status)
          && h("button", { type: "button", class: "quiet", onclick: () => act({ action: "cancel", key: task.key }, `${task.key} cancelada`) }, "Cancelar tarea"))));
}

function row(task) {
  const open = selected === task.key;
  return h("li", { class: "task" },
    h("button", { type: "button", class: "task-head", id: `task-${task.key}`, "aria-expanded": String(open),
      onclick: () => { selected = open ? null : task.key; render(); } },
      h("span", {}, h("span", { class: "key" }, task.title), doing(task)),
      h("span", { class: "lane", id: `lane-${task.key}`, "aria-hidden": "true" }),
      h("span", { class: "num used" }, task.usage ? compact(task.usage.input + task.usage.output) : "")),
    open && detail(task));
}

function work() {
  const { run, tasks, questions, spent, broken } = state;
  if (state.opening) return [h("h1", {}, state.project), h("p", { class: "state" }, "Abriendo…")];
  if (broken) {
    return [h("h1", {}, state.project), h("p", { class: "state" }, broken),
      h("p", { class: "row" }, h("button", { type: "button", onclick: () => act({ action: "forget" }, "Quitado de la lista. Sus archivos siguen donde estaban.") }, "Quitar de la lista"))];
  }
  if (!flow) return [h("h1", {}, "Aún no hay proyectos"), h("p", { class: "state" }, "Añade la carpeta de uno, o empieza en una terminal con: flk run")];
  if (!run) return [h("h1", {}, "¿Qué construimos?"), h("p", { class: "state" }, "Reparte un objetivo entre tus agentes y comprueba el resultado con código."), ...questions.map(need)];
  const cached = spent.input ? `, ${Math.round((100 * spent.cached) / spent.input)}% de la entrada en caché` : "";
  const cost = spent.usd ? ` · ${spent.usd.toFixed(2)} USD` : "";
  const parts = [
    viewed && h("p", { class: "back" }, h("button", { type: "button", id: "back", class: "quiet", onclick: () => look(null) }, "← Volver al trabajo actual")),
    h("h1", {}, run.title || run.goal),
    h("p", { class: "state" }, h("strong", {}, halted(run, state.supervisor) ? "Detenido" : RUN[run.status]), spent.turns ? ` · ${spent.turns} turnos${cached}${cost}` : ""),
    questions.map(need),
    run.status === "review" && !viewed && !questions.some((q) => q.kind === "merge") && h("p", { class: "result" }, "Dijiste que ahora no. Para fusionarlo, ejecuta en una terminal: flk merge"),
  ];
  if (tasks.length) {
    parts.push(h("section", { class: "lanes", "aria-label": "Tareas" }, h("div", { class: "scale", "aria-hidden": "true" }, h("div", { class: "axis", id: "axis" }), h("span", {}, "Tokens")),
      h("ol", {}, tasks.map(row)),
      h("p", { class: "legend", "aria-hidden": "true" }, h("span", {}, h("i"), "Modelo trabajando"), h("span", {}, h("i", { class: "check" }), "Comprobación, sin tokens"),
        h("span", {}, h("i", { class: "wait" }), "Espera, sin tokens"))));
  }
  if (!OPEN.includes(run.status)) {
    if (run.summary) parts.push(h("p", { class: "result" }, run.summary));
  }
  return parts.flat();
}

// ---------------------------------------------------------------- results
/** Ask for them only when the job moves on: it reads the whole branch. */
async function fetchResults() {
  const { run, tasks } = state;
  const key = run ? [flow, run.id, run.status, tasks.filter((t) => t.status === "done").length].join("/") : "";
  if (key === found.key) return;
  const same = run && found.key.startsWith(`${flow}/${run.id}/`);
  const before = found.pictures;
  found = same ? { ...found, key } : { key, data: null, pictures: [], open: null, text: "" };
  if (!same) before.forEach((p) => URL.revokeObjectURL(p.url));
  if (!run) return;
  const ask = `id=${flow}&run=${run.id}`;
  try {
    const data = await api(`/api/results?${ask}`);
    if (found.key !== key) return;
    found.data = data;
    render();
    const pictures = (await Promise.all(data.pictures.map(async (p) => {
      const response = await fetch(`/api/picture?${ask}&path=${encodeURIComponent(p.path)}`, { headers: { "X-Flock-Token": token } }).catch(() => null);
      return response?.ok ? { ...p, url: URL.createObjectURL(await response.blob()) } : null;
    }))).filter(Boolean);
    if (found.key !== key) { pictures.forEach((p) => URL.revokeObjectURL(p.url)); return; }
    if (same) before.forEach((p) => URL.revokeObjectURL(p.url));
    found.pictures = pictures;
    render();
    if (pictures.length < data.pictures.length) retry(key);
  } catch {
    retry(key);
  }
}

/** What did not arrive is asked for again, five times at most. */
function retry(key) {
  if ((retry.count = retry.key === key ? retry.count + 1 : 1) > 5) return;
  retry.key = key;
  setTimeout(() => { if (found.key === key) found.key = `${key}/`; }, 5000);
}

/** One file, or every change when there is no name. */
async function openFile(file) {
  const name = file ? file.name : "";
  if (found.open === name) { found.open = null; render(); return; }
  const { key } = found;
  found.wanted = name;
  const whole = file && file.document && file.added;
  try {
    const { text } = await api(`/api/${whole ? "file" : "diff"}?id=${flow}&run=${state.run.id}${file ? `&name=${encodeURIComponent(name)}` : ""}`);
    if (found.key !== key || found.wanted !== name) return;
    Object.assign(found, { open: name, text, whole: Boolean(whole) });
    render();
  } catch (error) {
    toast(error.message);
  }
}

function reader() {
  const lines = found.text.split("\n");
  const tone = (line) => (/^(\+\+\+|---|diff |index )/.test(line) ? "file" : line[0] === "+" ? "more" : line[0] === "-" ? "less" : line.startsWith("@@") ? "file" : null);
  return h("pre", { class: "reader", tabindex: "0", "aria-label": found.open || "Todos los cambios" },
    found.whole ? found.text : lines.slice(0, LINES).map((line) => h("span", { class: tone(line) }, `${line}\n`)),
    !found.whole && lines.length > LINES && h("span", { class: "file" }, `Hay ${lines.length - LINES} líneas más.`));
}

function results() {
  const { data, pictures, open } = found;
  const trials = state.trials || [];
  if (!data || !(data.files.length || pictures.length || trials.length)) return [];
  const shown = all.has("files") ? data.files : data.files.slice(0, FILES);
  return [
    h("h2", {}, "Resultados"),
    trials.length > 0 && h("ul", { class: "trials" }, trials.map((t) => h("li", {},
      h("a", { href: t.url, target: "_blank", rel: "noopener noreferrer" }, `Probar ${t.name || `el prototipo ${t.choice}`}`), t.chosen && h("span", { class: "muted" }, " · el elegido")))),
    pictures.length > 0 && h("ul", { class: "pictures" }, pictures.map((p) => h("li", {},
      h("a", { href: p.url, target: "_blank", rel: "noopener" }, h("img", { src: p.url, alt: `${p.task}, ${p.name}` })), h("span", { class: "muted" }, p.task)))),
    data.files.length > 0 && h("ul", { class: "files" }, shown.map((f, n) => h("li", {},
      h("button", { type: "button", id: `file-${n}`, "aria-expanded": String(open === f.name), onclick: () => openFile(f) },
        h("span", { class: "name" }, f.name), h("span", { class: "num muted" }, f.added === null ? "binario" : `+${f.added} −${f.removed}`)),
      open === f.name && reader()))),
    data.files.length > 0 && h("div", { class: "row" }, more("files", data.files.length, FILES, "archivos"),
      h("button", { type: "button", id: "diff", class: "quiet", "aria-expanded": String(open === ""), onclick: () => openFile(null) }, open === "" ? "Ocultar los cambios" : "Ver todos los cambios juntos")),
    open === "" && reader(),
  ];
}

const more = (list, count, limit, what) => count > limit && !all.has(list)
  && h("button", { type: "button", id: `more-${list}`, class: "quiet", onclick: () => { all.add(list); render(); } }, `Ver los ${count} ${what}`);

// ---------------------------------------------------------------- what comes next, and what came before
function next() {
  const { run, queue: waiting, broken } = state;
  if (!flow || broken || viewed || state.opening) return [];
  const busy = run && BUSY.includes(run.status);
  const list = waiting.length > 0 && [h("h2", {}, "En cola"), h("ol", { class: "queue" }, waiting.map((job, n) => h("li", {},
    h("span", { class: "name", title: job.goal }, job.title),
    n > 0 && h("button", { type: "button", id: `first-${job.id}`, class: "quiet", "aria-label": `Poner primero: ${job.title}`, onclick: () => act({ action: "first", run: job.id }, "Será el siguiente") }, "Poner primero"),
    h("button", { type: "button", id: `remove-${job.id}`, class: "quiet", "aria-label": `Quitar de la cola: ${job.title}`, onclick: () => act({ action: "remove", run: job.id }, "Quitado de la cola") }, "Quitar")))),
    !busy && !state.supervisor && h("p", { class: "row" }, h("button", { type: "button", id: "go-queue", class: "ink", onclick: () => act({ action: "resume" }, "Empieza el siguiente") }, "Empezar el siguiente"))];
  if (!busy) return [list, newWork(run ? "Siguiente trabajo" : "Describe el resultado que quieres")].flat();
  if (adding === "work") return [list, newWork("Siguiente trabajo. Empezará solo cuando termine el abierto"), h("button", { type: "button", id: "no-work", class: "quiet", onclick: () => show("") }, "Dejarlo")].flat();
  return [list, h("p", { class: "row" }, h("button", { type: "button", id: "add-work", onclick: () => show("work", "goal") }, "Añadir otro trabajo a la cola"))].flat();
}

function past() {
  const now = state.flows.find((f) => f.id === flow)?.run?.id;
  const jobs = (state.history || []).filter((job) => job.id !== now);
  if (!jobs.length) return [];
  const day = (ts) => new Date(ts * 1000).toLocaleDateString("es", { day: "numeric", month: "short" });
  return [h("h2", {}, "Trabajos anteriores"), h("ol", { class: "past" }, (all.has("jobs") ? jobs : jobs.slice(0, JOBS)).map((job) => h("li", {},
    h("button", { type: "button", id: `job-${job.id}`, "aria-current": viewed === job.id ? "true" : null, onclick: () => look(job.id) },
      h("span", { class: "name" }, job.title), h("span", { class: "muted" }, `${RUN[job.status] || job.status} · ${day(job.created_at)}`))))),
    more("jobs", jobs.length, JOBS, "trabajos")];
}

function look(run) {
  viewed = run;
  selected = null;
  refresh().then(() => window.scrollTo(0, 0)).catch((error) => toast(error.message));
}

function show(form, focus) {
  adding = form;
  render();
  if (focus) $(focus)?.focus();
}

// ---------------------------------------------------------------- projects
/** [what to say of it, tone] */
function mood(f) {
  if (!f.here) return ["No encuentro su carpeta", "bad"];
  if (f.error) return ["No se puede abrir", "bad"];
  const wait = f.queue ? ` · ${f.queue} en cola` : "";
  if (f.questions.length) return [`${f.questions.length > 1 ? `${f.questions.length} preguntas te esperan` : "Te espera a ti"}${wait}`, "you"];
  if (!f.run) return [`Sin trabajos${wait}`, ""];
  if (halted(f.run, f.supervisor)) return [`Detenido${wait}`, "bad"];
  const count = Object.values(f.tasks).reduce((a, b) => a + b, 0);
  const done = f.run.status === "running" && count ? ` · ${f.tasks.done || 0} de ${count}` : "";
  return [`${RUN[f.run.status]}${done}${wait}`, f.run.status === "failed" ? "bad" : ""];
}

function rail(flows) {
  const add = async (event) => {
    event.preventDefault();
    const path = (drafts.get("path") || "").trim();
    if (!path) { $("path").focus(); return; }
    const answer = await act({ action: "add", path }, "Proyecto añadido");
    if (!answer) return;
    forget("path");
    show("");
    location.hash = `#/${answer.id}`;
  };
  const sorted = [...flows].sort((a, b) => Boolean(b.questions.length) - Boolean(a.questions.length));
  return [h("h2", {}, "Proyectos"),
    h("ul", {}, sorted.map((f) => {
      const [text, tone] = mood(f);
      return h("li", {}, h("a", { href: `#/${f.id}`, id: `flow-${f.id}`, title: f.path, "aria-current": f.id === flow ? "page" : null, onclick: () => { if (viewed && f.id === flow) look(null); } },
        h("span", { class: "name" }, f.name), h("span", { class: `doing ${tone}` }, text)));
    })),
    adding === "project" ? h("form", { onsubmit: add }, field("path", "Ruta completa de la carpeta", "Ruta completa de la carpeta"),
      h("div", { class: "row" }, h("button", { class: "ink" }, "Añadir"), h("button", { type: "button", class: "quiet", onclick: () => show("") }, "Dejarlo")))
      : h("button", { type: "button", id: "add-project", class: "quiet", onclick: () => show("project", "path") }, "Añadir proyecto")];
}

// ---------------------------------------------------------------- side
function quota(accounts, now) {
  const active = accounts.filter((a) => a.enabled);
  if (!active.length) return h("p", { class: "muted" }, "No hay cuentas activas. Ejecuta flk config en una terminal.");
  return active.map((a) => h("div", { class: "account" },
    h("h3", {}, a.account),
    a.breakers.map((b) => h("p", { class: "doing bad" }, `Pausada por el proveedor, vuelve en ${span(b.cooldown_until - now)}`)),
    a.windows.length ? a.windows.map((w) => {
      const left = Math.round(100 - w.used_pct);
      return h("div", { class: "window" },
        h("span", {}, `${w.pool === "default" ? "" : `${w.pool}, `}${w.window}`),
        h("span", { class: "num" }, `${left}%`),
        h("div", { class: "meter", role: "img", "aria-label": `Queda el ${left}%` }, h("div", { class: left <= 10 ? "low" : null, style: { width: `${left}%` } })),
        w.resets_at ? h("span", { class: "muted" }, `Se reinicia en ${span(w.resets_at - now)}`) : null);
    }) : h("p", { class: "doing" }, a.error || (a.tool === "mock" ? "Agente simulado, sin límite" : "La CLI no informa de su cuota"))));
}

function feed(events) {
  const tone = { failed: "bad", error: "bad", blocker: "bad", question: "you" };
  events = events.filter((e) => e.kind !== "gate" || !/ (PASS|SKIPPED)$/.test(e.text));
  if (!events.length) return h("li", {}, h("span"), h("p", { class: "muted" }, "Aquí aparecerá lo que haga el equipo."));
  return [...events].reverse().map((e) => h("li", {}, h("time", { class: "num" }, clock(e.ts)),
    h("p", { class: tone[e.kind] || null }, e.text.length > 180 ? `${e.text.slice(0, 180)}…` : e.text)));
}

// ---------------------------------------------------------------- loop
function render() {
  const { run, tasks, questions } = state;
  const waiting = state.flows.reduce((sum, f) => sum + f.questions.length, 0);
  document.title = waiting ? `(${waiting}) Flock` : "Flock";
  draw("rail", [state.flows.map((f) => [f.id, f.name, ...mood(f)]), flow, viewed, adding === "project"], () => rail(state.flows));
  $("project").textContent = state.project;
  draw("controls", run && [flow, viewed, run.status, run.level, run.size, state.supervisor, armed === run.id], () => controls(run));
  const still = tasks.map(({ step_at, step, lane: _, ...rest }) => rest);
  draw("work", [run && { ...run, warned: 0 }, still, questions, state.spent, selected, flow, viewed, state.broken, state.supervisor, state.opening], work);
  if (run && tasks.length) {
    for (const task of tasks) $(`doing-${task.key}`)?.replaceWith(doing(task));
    for (const task of tasks) $(`lane-${task.key}`)?.replaceChildren(...lane(task, run, state.now));
    $("axis")?.replaceChildren(...axis(run, state.now));
  }
  draw("results", [found.key, found.data, found.pictures.map((p) => p.url), found.open, found.text, all.has("files"), state.trials], results);
  draw("next", [flow, viewed, state.broken, run && BUSY.includes(run.status), Boolean(run), state.queue, adding === "work", state.level, state.supervisor, state.opening], next);
  draw("past", [flow, viewed, state.history, all.has("jobs"), state.flows.find((f) => f.id === flow)?.run?.id], past);
  draw("quota", [state.quota, Math.floor(state.now / 60)], () => quota(state.quota, state.now));
  draw("feed", state.events.map((e) => e.id), () => feed(state.events));
}

const NOTHING = { project: "", run: null, tasks: [], questions: [], queue: [], history: [], trials: [], events: [], spent: null, supervisor: false };
const kept = new Map();  // What was being written in each project.

/** What was open belongs to the project they have left. */
function leave(to) {
  kept.set(flow, new Map(drafts));
  drafts.clear();
  drawn.clear();
  viewed = selected = armed = null;
  adding = "";
  all.clear();
  flow = to;
}
window.addEventListener("hashchange", () => {
  leave(location.hash.replace("#/", ""));
  if (!state) return;  // Never the old project under the new name: its buttons would act on the new one.
  state = { ...state, ...NOTHING, broken: "", project: state.flows.find((f) => f.id === flow)?.name || "", opening: true };
  found = { key: "", data: null, pictures: [], open: null, text: "" };
  render();
});

let asked = 0, shown = 0, good = Date.now();

async function refresh() {
  const turn = ++asked;
  const seen = await api("/api/overview");
  if (!seen.flows.some((f) => f.id === flow)) {
    if (flow) leave("");  // It has left the list: what was written for it must not go to another.
    flow = (seen.flows.find((f) => f.questions.length) || seen.flows[0] || {}).id || "";
    history.replaceState(null, "", `#/${flow}`);
  }
  const card = seen.flows.find((f) => f.id === flow);
  if (viewed && card?.run?.id === viewed) viewed = null;
  const [project, job] = [flow, viewed];
  let answer = { ...NOTHING, now: seen.now, project: card ? card.name : "" };
  if (card && !card.here) answer.broken = `No encuentro la carpeta ${card.path}. Si la has movido, añádela otra vez desde su sitio nuevo.`;
  else if (card && card.error) answer.broken = card.error;
  else if (card) {
    try {
      answer = await api(`/api/flow?id=${project}${job ? `&run=${job}` : ""}`);
    } catch (error) {
      if (!error.status) throw error;
      answer.broken = error.message;  // Only this project fails: the others go on.
    }
  }
  if (project !== flow || job !== viewed || turn < shown) return;  // They have gone somewhere else, or a newer answer came first.
  shown = turn;
  state = { ...answer, ...(job ? { questions: [] } : {}), quota: seen.quota, flows: seen.flows, level: seen.level };
  render();
  fetchResults();
  good = Date.now();
  notice("");
}

$("refresh").addEventListener("click", () => {
  toast("Preguntando a cada cuenta…");
  act({ action: "quota" }, "Cuotas actualizadas");
});

let offline = false, looked = 0;
(async function loop() {
  if (!document.hidden || Date.now() - looked > 30000) {  // Hidden, now and then: the title says if somebody waits.
    looked = Date.now();
    try {
      await refresh();
      offline = false;
    } catch (error) {
      offline = true;
      const old = state ? ` Lo que ves es de las ${clock(good / 1000)}.` : "";
      notice(error.lost ? `Sin conexión con el panel.${old} Ábrelo otra vez con: flk dashboard` : `El panel no responde bien.${old} Sigo intentándolo.`);
    }
  }
  setTimeout(loop, offline ? 4000 : 1200);
})();
window.addEventListener("hashchange", () => {
  flow = location.hash.replace("#/", "");
  selected = null;
  drafts.clear();  // What was written for one project must not be sent to another.
  drawn.clear();
  refresh().catch(() => {});
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh().catch(() => {}); });
window.addEventListener("hashchange", () => { for (const [id, text] of kept.get(flow) || []) drafts.set(id, text); });
