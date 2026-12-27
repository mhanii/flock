"use strict";
// Everything from agents is inserted as text, never as HTML.

const token = document.querySelector('meta[name="flock-token"]').content;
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

let state = null;
let flow = location.hash.replace("#/", "");
let selected = null;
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

async function api(path, body) {
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: { "X-Flock-Token": token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "No se pudo completar");
  return data;
}

async function act(body, done) {
  try {
    await api("/api/action", { id: flow, ...body, ...(body.action === "answer" ? { question: body.id, id: flow } : {}) });
    if (done) toast(done);
    await refresh();
    return true;
  } catch (error) {
    toast(error.message);
    return false;
  }
}

/** Redraw a region only when its data changes, keeping what the person is typing. */
function draw(id, data, build) {
  const signature = JSON.stringify(data);
  if (drawn.get(id) === signature) return;
  drawn.set(id, signature);
  const box = $(id);
  const focus = document.activeElement && box.contains(document.activeElement) ? document.activeElement : null;
  const [name, start, end] = focus ? [focus.id, focus.selectionStart, focus.selectionEnd] : [];
  box.replaceChildren(...[build()].flat().filter(Boolean));
  const again = name && $(name);
  if (again) {
    again.focus({ preventScroll: true });
    if (typeof start === "number") again.setSelectionRange(start, end);
  }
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
  if (!run || !OPEN.includes(run.status)) return [];
  return [
    h("div", { class: "level", role: "group", "aria-label": "Autonomía" }, Object.entries(LEVELS).map(([level, title]) =>
      h("button", { type: "button", title, "aria-label": `${level}. ${title}`, "aria-pressed": String(run.level === level),
        onclick: () => act({ action: "level", level }, title) }, level))),
    run.size && h("div", { class: "level", role: "group", "aria-label": "Tamaño" }, Object.entries(SIZES).map(([size, [word, title]]) =>
      h("button", { type: "button", title, "aria-label": title, "aria-pressed": String(run.size === size),
        onclick: () => act({ action: "size", size }, title) }, word))),
    h("button", { type: "button", onclick: stop }, "Parar"),
  ].filter(Boolean);
}

let armed = 0;
function stop(event) {
  if (Date.now() - armed < 4000) {
    act({ action: "stop" }, "Parado. Los cambios siguen en sus ramas.");
    return;
  }
  armed = Date.now();
  const button = event.currentTarget;
  button.textContent = "Pulsa otra vez para parar";
  setTimeout(() => { button.textContent = "Parar"; }, 4000);
}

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
      h("span", { class: "muted" }, "Un cambio pequeño va directo a un agente. En lo demás verás el plan antes de que nadie toque el código.")));
}

function need(q) {
  const id = `answer-${q.id}`;
  const alert = q.type === "blocker";
  const reply = async (text) => { if (await act({ action: "answer", id: q.id, text }, "Respondido")) forget(id); };
  const options = alert ? ["Visto"] : q.options;
  return h("section", { class: `need${alert ? " alert" : ""}`, "aria-label": TITLES[q.kind] || "Pregunta" },
    h("h2", {}, TITLES[q.kind] || "Te necesitan", q.sender !== "flock" ? `: ${q.sender}` : ""),
    h("p", { class: "text" }, q.text),
    h("div", { class: "row" }, options.map((option, n) =>
      h("button", { type: "button", class: n === 0 ? "main" : null, onclick: () => reply(option) }, option[0].toUpperCase() + option.slice(1)))),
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
  return h("span", { class: `doing${tone}` }, `${DOING[task.status]}${live}${retry}`);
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
  const open = OPEN.includes(state.run.status) && task.status !== "cancelled";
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
  const { run, tasks, questions, spent } = state;
  if (!run) {
    return [h("h1", {}, "¿Qué construimos?"), h("p", { class: "state" }, "Reparte un objetivo entre tus agentes y comprueba el resultado con código."),
      newWork("Describe el resultado que quieres")];
  }
  const cached = spent.input ? `, ${Math.round((100 * spent.cached) / spent.input)}% de la entrada en caché` : "";
  const cost = spent.usd ? ` · ${spent.usd.toFixed(2)} USD` : "";
  const parts = [
    h("h1", {}, run.title || run.goal),
    h("p", { class: "state" }, h("strong", {}, RUN[run.status]), spent.turns ? ` · ${spent.turns} turnos${cached}${cost}` : ""),
    questions.map(need),
  ];
  if (tasks.length) {
    parts.push(h("section", { class: "lanes", "aria-label": "Tareas" }, h("div", { class: "scale", "aria-hidden": "true" }, h("div", { class: "axis", id: "axis" }), h("span", {}, "Tokens")),
      h("ol", {}, tasks.map(row)),
      h("p", { class: "legend", "aria-hidden": "true" }, h("span", {}, h("i"), "Modelo trabajando"), h("span", {}, h("i", { class: "check" }), "Comprobación, sin tokens"),
        h("span", {}, h("i", { class: "wait" }), "Espera, sin tokens"))));
  }
  if (!OPEN.includes(run.status)) {
    if (run.summary) parts.push(h("p", { class: "result" }, run.summary));
    parts.push(h("div", { class: "new-later" }, newWork("Siguiente trabajo")));
  }
  return parts.flat();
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
  document.title = questions.length ? `(${questions.length}) Flock` : "Flock";
  $("project").textContent = state.project;
  draw("controls", run && [run.status, run.level, run.size], () => controls(run));
  const still = tasks.map(({ step_at, lane: _, ...rest }) => rest);
  draw("work", [run && { ...run, warned: 0 }, still, questions, state.spent, selected], work);
  if (run && tasks.length) {
    for (const task of tasks) $(`lane-${task.key}`)?.replaceChildren(...lane(task, run, state.now));
    $("axis")?.replaceChildren(...axis(run, state.now));
  }
  draw("quota", [state.quota, Math.floor(state.now / 60)], () => quota(state.quota, state.now));
  draw("feed", state.events.map((e) => e.id), () => feed(state.events));
}

async function refresh() {
  const all = await api("/api/overview");
  if (!all.flows.some((f) => f.id === flow)) flow = (all.flows.find((f) => f.questions.length) || all.flows[0] || {}).id;
  if (!flow) return;
  state = { ...(await api(`/api/flow?id=${flow}`)), quota: all.quota };
  render();
}

$("refresh").addEventListener("click", async (event) => {
  event.target.disabled = true;
  await act({ action: "quota" }, "Cuotas actualizadas");
  event.target.disabled = false;
});

let offline = false;
(async function loop() {
  try {
    if (!document.hidden) await refresh();
    offline = false;
  } catch {
    if (!offline) toast("El panel ha perdido la conexión. Vuelve a abrirlo con: flk dashboard");
    offline = true;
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
