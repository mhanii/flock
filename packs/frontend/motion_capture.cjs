// Plays every promised animation on a controlled clock, photographs its key moments and measures what goes wrong.
const { launch, launchPlain } = require("./browser.cjs");
const fs = require("node:fs");
const path = require("node:path");

const STEP = 16;           // Virtual milliseconds between two samples.
const QUIET = 600;         // Nothing moved for this long: the animation is over.
const DESKTOP = { width: 1280, height: 800 };
const MOBILE = { width: 390, height: 844 };

// ------------------------------------------------------------------ inside the page
function pageScript() {
  const nativeFrame = window.requestAnimationFrame.bind(window);
  // The same dice in every run, so that two runs differ only in what the visitor did.
  let seed = 20261225;
  Math.random = () => { seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  crypto.getRandomValues = a => { const b = new Uint8Array(a.buffer, a.byteOffset, a.byteLength); for (let i = 0; i < b.length; i++) b[i] = Math.random() * 256; return a; };
  const known = new Map();  // Animation -> true while this script drives it.
  const seen = new Map();   // Element -> its recorded states.
  const cap = { on: false, now: 0, zero: 0, draws: 0, lastChange: 0 };
  window.__cap = cap;

  for (const kind of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    for (const name of ["drawArrays", "drawElements", "drawArraysInstanced", "drawElementsInstanced"]) {
      const original = kind && kind.prototype[name];
      if (original) kind.prototype[name] = function (...args) { cap.draws += 1; cap.canvas = this.canvas; return original.apply(this, args); };
    }
  }

  for (const name of ["stroke", "fill", "fillRect", "drawImage", "putImageData"]) {
    const original = CanvasRenderingContext2D.prototype[name];
    CanvasRenderingContext2D.prototype[name] = function (...args) { cap.draws += 1; cap.canvas = this.canvas; return original.apply(this, args); };
  }

  const endOf = a => (a.effect ? a.effect.getComputedTiming().endTime : 0);
  // CSS transitions, CSS animations and Web Animations ignore a fake clock, so they are paused and moved by hand.
  const adopt = fresh => {
    for (const a of document.getAnimations()) {
      if (known.has(a) || a.playState !== "running" || !(a.timeline instanceof DocumentTimeline)) continue;
      const at = Number(a.currentTime) || 0;
      a.pause();
      a.currentTime = fresh ? 0 : at;
      known.set(a, true);
    }
  };
  (function watch() { if (cap.on) adopt(true); nativeFrame(watch); })();

  cap.start = () => { adopt(false); cap.on = true; };
  cap.advance = ms => {
    cap.now += ms;
    for (const a of [...known.keys()]) {
      if (a.playState === "idle" || a.playState === "finished") { known.delete(a); continue; }
      if (a.playState === "running") a.pause();
      const next = Number(a.currentTime) + ms * a.playbackRate;
      const end = endOf(a);
      if ((a.playbackRate >= 0 && next >= end) || (a.playbackRate < 0 && next <= 0)) { a.finish(); known.delete(a); } else a.currentTime = next;
    }
  };

  const name = el => {
    const mark = el.getAttribute("data-motion");
    const cls = typeof el.className === "string" && el.className.trim() ? "." + el.className.trim().split(/\s+/)[0] : "";
    const text = (el.innerText || el.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 32);
    return (mark ? `[data-motion=${mark}]` : el.tagName.toLowerCase() + (el.id ? "#" + el.id : cls)) + (text ? ` "${text}"` : "");
  };
  cap.sample = () => {
    const opacity = new Map();
    let count = 0;
    for (const el of document.body.querySelectorAll("*")) {
      if (/^(SCRIPT|STYLE|TEMPLATE|DEFS|TITLE|META|LINK)$/i.test(el.tagName) || (count += 1) > 2500) continue;
      const s = getComputedStyle(el);
      const o = Number(s.opacity) * (opacity.get(el.parentElement) ?? 1) * (s.visibility === "hidden" ? 0 : 1);
      opacity.set(el, o);
      const r = el.getBoundingClientRect();
      const rows = seen.get(el);
      const last = rows && rows[rows.length - 1];
      if (last && Math.abs(last[1] - r.x) < 0.25 && Math.abs(last[2] - r.y) < 0.25 && Math.abs(last[3] - r.width) < 0.25
        && Math.abs(last[4] - r.height) < 0.25 && Math.abs(last[5] - o) < 0.01 && last[6] === s.filter) continue;
      const row = [cap.now, r.x, r.y, r.width, r.height, o, s.filter, scrollY];
      if (rows) { rows.push(row); cap.lastChange = cap.now; } else { seen.set(el, [row]); if (cap.now) cap.lastChange = cap.now; }
    }
  };
  // One step of virtual time has passed. Waits for a real frame, so that transitionend and friends are delivered.
  cap.settle = async () => { await new Promise(nativeFrame); if (cap.on) adopt(true); cap.sample(); return { now: cap.now, quiet: cap.now - cap.lastChange, running: [...known.keys()].some(a => endOf(a) !== Infinity) }; };

  const marked = id => (id ? [...document.querySelectorAll(`[data-motion~="${CSS.escape(id)}"]`)] : []);
  // How far it went. Growing is not moving, being scrolled past is not an animation, and neither is staying fixed.
  const travel = all => {
    const rows = all.filter(r => r[3] > 0 && r[4] > 0);  // Without the moments when it was not displayed.
    const far = (fx, fy, page) => Math.max(...rows.map(r => Math.hypot(r[1] + r[3] * fx - rows[0][1] - rows[0][3] * fx,
      r[2] + r[4] * fy - rows[0][2] - rows[0][4] * fy + page * (r[7] - rows[0][7]))), 0);
    return Math.min(...[[0, 0], [1, 0], [0, 1], [1, 1], [0.5, 0.5]].flatMap(([x, y]) => [far(x, y, 0), far(x, y, 1)]));
  };
  // What happened since the trigger, starting from the state just before it.
  const history = el => {
    const rows = seen.get(el) || [];
    const first = rows.findLastIndex(r => r[0] <= cap.zero);
    return first > 0 ? rows.slice(first) : rows;
  };
  const relative = (rows, base) => rows.map(r => { const p = base[Math.max(0, base.findLastIndex(q => q[0] <= r[0]))]; return [r[0], r[1] - p[1], r[2] - p[2], r[3], r[4], r[5], r[6], 0]; });
  // Elements that moved, without the ones that only followed their parent.
  const movers = () => [...seen.keys()].filter(el => {
    const rows = el.isConnected ? history(el) : [];
    if (rows.length < 2 || travel(rows) <= 8) return false;
    const base = history(el.parentElement);
    return base.length < 2 || travel(relative(rows, base)) > 8;
  });
  const endless = () => new Set([...known.keys()].filter(a => endOf(a) === Infinity && a.effect.target).map(a => a.effect.target));

  // Text and controls that something which moved is hiding now that everything is still.
  const covered = id => {
    const moved = new Set([...marked(id), ...movers()]);
    const overlay = el => el.closest('dialog, [role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], [role="tooltip"], [popover], [aria-modal="true"]');
    const style = document.createElement("style");
    style.textContent = "*{pointer-events:auto!important}";
    document.head.append(style);
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    while (walker.nextNode() && out.length < 6) {
      const node = walker.currentNode;
      const host = node.parentElement;
      if (!node.data.trim() || !host || !host.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
      range.selectNodeContents(node);
      let worst = 0, cover = null;
      for (const r of [...range.getClientRects()].slice(0, 12)) {
        if (r.width < 4) continue;
        const points = Math.max(3, Math.min(120, Math.round(r.width / 8)));
        let hidden = 0, who = null;
        for (let i = 0; i < points; i++) {
          const x = r.left + (r.width * (i + 0.5)) / points, y = r.top + r.height / 2;
          if (x < 0 || x > innerWidth || y < 0 || y > innerHeight) continue;
          const top = document.elementFromPoint(x, y);
          if (!top || top === host || host.contains(top) || top.contains(host)) continue;
          let el = top;
          while (el && !moved.has(el)) el = el.parentElement;
          if (el && !el.contains(host) && !overlay(el) && Number(getComputedStyle(el).opacity) > 0.3) { hidden += 1; who = el; }
        }
        // Two or three letters in a row are enough to make a line unreadable, however long the paragraph is.
        const width = (hidden * r.width) / points;
        if (who && (width >= 18 || width >= 0.4 * r.width) && width > worst) { worst = width; cover = who; }
      }
      if (cover) out.push({ text: node.data.trim().replace(/\s+/g, " ").slice(0, 60), px: Math.round(worst), by: name(cover) });
    }
    style.remove();
    return out;
  };

  cap.report = id => {
    const targets = marked(id);
    const list = targets.length || id ? targets : movers();
    const loops = endless();
    const looping = el => { for (let e = el; e; e = e.parentElement) if (loops.has(e)) return true; return false; };
    const elements = list.map(el => {
      const rows = history(el);
      const steps = rows.slice(1).map((r, i) => ({ t: r[0], gap: r[0] - rows[i][0], d: Math.hypot(r[1] - rows[i][1], r[2] - rows[i][2]), o: Math.min(r[5], rows[i][5]) }));
      // A teleport: one step far longer than the ones around it, while the element could be seen.
      const jump = steps.length < 4 || (!id && !steps.some((x, i) => i > 2 && steps[i - 1].gap <= 40 && steps[i - 2].gap <= 40 && x.gap <= 40 && x.d > 2 && steps[i - 1].d > 2)) ? null : steps.find((s, i) => {
        const near = Math.max(steps[i - 1] && s.t - steps[i - 1].t < 80 ? steps[i - 1].d : 0, steps[i + 1] && steps[i + 1].t - s.t < 80 ? steps[i + 1].d : 0);
        return s.o > 0.15 && s.d > 24 && s.d > 5 * Math.max(near, 1);
      });
      // The longest stretch of uninterrupted movement, in samples. A change of place in one step is not movement.
      const glide = steps.reduce((g, x) => { g.run = x.d > 0.5 && x.gap <= 40 ? g.run + 1 : 0; g.max = Math.max(g.max, g.run); return g; }, { run: 0, max: 0 }).max;
      const last = rows[rows.length - 1];
      const box = rows.filter(r => r[5] > 0.05 && r[3] > 0).reduce((b, r) => [Math.min(b[0], r[1]), Math.min(b[1], r[2]), Math.max(b[2], r[1] + r[3]), Math.max(b[3], r[2] + r[4])], [1e9, 1e9, -1e9, -1e9]);
      return { name: name(el), canvas: el.tagName === "CANVAS" || Boolean(el.querySelector("canvas")), changes: rows.length - 1, glide, loop: looping(el), travel: Math.round(travel(rows)),
        start: rows[1] ? rows[1][0] : null, end: last ? last[0] : null, rest: last ? [last[1], last[2], last[3], last[4], last[5]] : null,
        jump: jump ? { t: jump.t, px: Math.round(jump.d) } : null, box };
    });
    const moved = cap.draws > 0 || [...seen.keys()].some(el => history(el).length > 1);
    return { moved, found: targets.length, elements, covered: covered(id), draws: cap.draws,
      endless: [...known.keys()].filter(a => endOf(a) === Infinity).length };
  };
  cap.frames = ms => new Promise(done => {  // Real time between two frames, for the run without the fake clock.
    const gaps = [], begin = performance.now();
    let last = begin;
    nativeFrame(function f() { const t = performance.now(); gaps.push(t - last); last = t; if (t - begin < ms) nativeFrame(f); else done(gaps.slice(1)); });
  });
}

// ------------------------------------------------------------------ driving one animation
async function open(browser, url, { viewport, reduced = false, clock = true }) {
  const context = await browser.newContext({ viewport, reducedMotion: reduced ? "reduce" : "no-preference", hasTouch: viewport.width < 600 });
  await context.addInitScript(pageScript);
  const page = await context.newPage();
  const errors = [];
  let pending = 0;
  const quick = r => !["websocket", "eventsource", "media"].includes(r.resourceType());
  page.on("request", r => { if (quick(r)) pending += 1; });
  for (const event of ["requestfinished", "requestfailed"]) page.on(event, r => { if (quick(r)) pending -= 1; });
  page.on("pageerror", e => errors.push(e.message.slice(0, 200)));
  const t0 = Date.now();
  if (clock) await page.clock.install({ time: t0 });
  const network = async () => { for (let i = 0; pending > 0 && i < 100; i++) await new Promise(r => setTimeout(r, 20)); };
  const freeze = async () => { await page.clock.pauseAt(new Date(Date.now() + 1000)); await page.evaluate(() => window.__cap.start()); };
  const tick = async (ms = STEP) => {
    await network();  // A server that takes 200 ms must not look like a pause of the animation.
    await page.evaluate(n => window.__cap.advance(n), ms);
    await page.clock.runFor(ms);
    return page.evaluate(() => window.__cap.settle());
  };
  return { context, page, errors, tick, freeze, url, move: (x, y) => page.mouse.move(x, y) };
}

async function target(page, beat) {
  const id = beat.id && beat.id.replace(/"/g, "");
  for (const css of [beat.target, id && `[data-motion-trigger~="${id}"]`, beat.trigger === "click" && '[data-testid="demo-start"]', id && `[data-motion~="${id}"]`]) {
    if (!css) continue;
    const el = page.locator(css).first();
    if (await el.count() && await el.isVisible()) return el;
  }
  return null;
}

async function fire(run, beat, el) {
  const { page, tick } = run;
  if (beat.trigger === "click") await el.click({ timeout: 3000, noWaitAfter: true, force: true });
  if (beat.trigger === "hover") await el.hover({ timeout: 3000, force: true });
  if (beat.trigger === "drag") {
    const b = await el.boundingBox();
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    await page.mouse.down();
    for (let i = 1; i <= 12; i++) { await page.mouse.move(b.x + b.width / 2 + i * 14, b.y + b.height / 2 + i * 2); await tick(); }
    await page.mouse.up();
  }
}

// The pointer crosses the area like a person who explores it: five places, with a stop in each.
const PATH = [[0.25, 0.35], [0.72, 0.3], [0.62, 0.72], [0.3, 0.62], [0.5, 0.45]];
async function explore(run, area, atStop = async () => {}) {
  let [x, y] = [area.x + area.width * 0.5, area.y + area.height * 0.9];
  for (const [i, [px, py]] of PATH.entries()) {
    const [tx, ty] = [area.x + area.width * px, area.y + area.height * py];
    for (let k = 1; k <= 8; k++) { await run.move(x + ((tx - x) * k) / 8, y + ((ty - y) * k) / 8); await run.tick(); }
    [x, y] = [tx, ty];
    for (let k = 0; k < 12; k++) await run.tick();
    await atStop(i);
  }
}

// Pictures of the area at each stop. `still` waits the same time without touching the pointer.
async function playPointer(run, beat, { take = null, still = false, only = false } = {}) {
  const { page } = run;
  const el = await ready(run, beat);
  if (!el) return null;
  await page.evaluate(() => { window.__cap.zero = window.__cap.now; });
  if (only) await page.addStyleTag({ content: `body *{visibility:hidden!important}[data-motion~="${beat.id}"],[data-motion~="${beat.id}"] *{visibility:visible!important}` });
  const size = page.viewportSize(), b = (await el.boundingBox()) || { x: 0, y: 0, ...size };
  const area = { x: Math.max(0, b.x), y: Math.max(0, b.y) };
  area.width = Math.max(1, Math.min(size.width, b.x + b.width) - area.x);
  area.height = Math.max(1, Math.min(size.height, b.y + b.height) - area.y);
  const shots = [];
  if (take) await take("before");
  await explore(still ? { ...run, move: async () => {} } : run, area, async i => {
    if (take) await take(`pointer ${i + 1}`);
    if (only) shots.push(await page.screenshot({ clip: area }));
  });
  const report = await page.evaluate(id => window.__cap.report(id), beat.id || null);
  return { ...report, elements: report.elements.map(e => ({ ...e, jump: null })), shots, errors: run.errors };
}

// How much of two series of pictures differs, from 0 to 1: the largest difference of the series.
// Does it answer the pointer? The page is alive, so two pictures always differ. The pointer goes left, right, left, right... in one page: if the
// page answers, a picture looks more like the one before the last (same place, longer ago) than like the last one (another place, more recent).
// What moves by itself does the opposite, so nothing has to be known about how it moves.
async function sway(browser, run, beat) {
  const { page, tick } = run, el = await ready(run, beat), size = page.viewportSize();
  if (!el) return { other: 0, same: 0 };
  await page.addStyleTag({ content: `body *{visibility:hidden!important}[data-motion~="${beat.id}"],[data-motion~="${beat.id}"] *{visibility:visible!important}` });
  const b = (await el.boundingBox()) || { x: 0, y: 0, ...size };
  const [l, t] = [Math.max(0, b.x), Math.max(0, b.y)], [r, d] = [Math.min(size.width, b.x + b.width), Math.min(size.height, b.y + b.height)];
  const spot = left => [l + (r - l) * (left ? 0.3 : 0.7), t + (d - t) * (left ? 0.42 : 0.58)];
  const shots = [];
  let [x, y] = spot(false);
  for (let i = 0; i < 40; i++) { await run.move(x + (i % 2) * 6, y); await tick(32); }  // Time to appear, for what waits for a visitor.
  for (let turn = 0; turn < 6; turn++) {
    const [tx, ty] = spot(turn % 2 === 0);
    for (let k = 1; k <= 6; k++) { await run.move(x + ((tx - x) * k) / 6, y + ((ty - y) * k) / 6); await tick(); }
    [x, y] = [tx, ty];
    for (let k = 0; k < 10; k++) await tick(32);
    shots.push(await page.screenshot());
  }
  const mean = async gap => { const all = await Promise.all(shots.slice(gap).map((s, i) => difference(browser, [shots[i]], [s]))); return all.reduce((a, v) => a + v, 0) / all.length; };
  const [other, same] = await Promise.all([mean(1), mean(2)]);
  return { other, same };
}

// "yes", "none", "calm-none" (only without reduced motion) or "unsure". One clean proof is enough, and the cleanest goes first: with reduced
// motion the page is still, so what changes is the pointer's doing. The others are for pages that also move then, or that are dead then.
async function answers(browser, once, beat) {
  const SEEN = 0.004, proves = s => s.other >= SEEN && s.other > 1.25 * s.same;
  const calm = await once({ reduced: true }, run => sway(browser, run, beat));
  if (proves(calm)) return "yes";
  const [free, ...runs] = await Promise.all([once({}, run => sway(browser, run, beat)),
    ...[false, false, true, true].map(still => once({}, run => playPointer(run, beat, { still, only: true })).then(r => r.shots))]);
  // Two loads with the pointer and two without it: every pair that crosses must differ more than those of the same kind, not one by luck.
  const [a, b, c, d] = runs, far = (x, y) => difference(browser, x, y);
  const [ab, cd, ...across] = await Promise.all([far(a, b), far(c, d), far(a, c), far(a, d), far(b, c), far(b, d)]);
  const change = Math.min(...across), alone = Math.max(ab, cd);
  if (proves(free) || (change >= SEEN && change > 1.5 * alone)) return calm.other < SEEN ? "calm-none" : "yes";
  return calm.other < SEEN || change < SEEN ? "none" : "unsure";
}

async function difference(browser, one, two) {
  const page = await browser.newPage();
  try {
    return await page.evaluate(async pairs => {
      const read = async data => { const i = new Image(); i.src = "data:image/png;base64," + data; await i.decode(); const c = new OffscreenCanvas(i.width, i.height).getContext("2d"); c.drawImage(i, 0, 0); return c.getImageData(0, 0, i.width, i.height).data; };
      let most = 0;
      for (const [a, b] of pairs) {
        const [p, q] = [await read(a), await read(b)];
        let n = 0;
        for (let i = 0; i < p.length; i += 4) if (Math.abs(p[i] - q[i]) + Math.abs(p[i + 1] - q[i + 1]) + Math.abs(p[i + 2] - q[i + 2]) > 36) n += 1;
        most = Math.max(most, (4 * n) / p.length);
      }
      return most;
    }, one.map((s, i) => [s.toString("base64"), two[i].toString("base64")]));
  } finally { await page.close(); }
}

// Everything up to the moment before the trigger. Returns the trigger's element, null if the page has none.
// Somebody arrives: some pages wait for the pointer to begin. It ends at the edge, where it covers nothing.
async function arrive({ page, tick }) {
  const { width, height } = page.viewportSize();
  for (let i = 0; i <= 10; i++) { await page.mouse.move(width * (0.35 + 0.03 * i), height * (0.6 - 0.02 * i)); await tick(); }
  await page.mouse.move(width - 2, height * 0.5);
}

async function ready(run, beat) {
  const { page, freeze, tick } = run;
  await page.goto(run.url, { waitUntil: "load", timeout: 30000 });
  if (beat.trigger === "load") { await freeze(); return true; }
  await page.waitForLoadState("networkidle", { timeout: 4000 }).catch(() => {});
  await page.evaluate(() => document.fonts.ready.then(() => null));
  await freeze();
  for (let i = 0; i < 60; i++) if ((await tick(48)).quiet > 400) break;  // Let the entrance finish first.
  await arrive(run);
  for (let i = 0; i < 60; i++) if ((await tick(48)).quiet > 400) break;
  if (beat.trigger === "scroll") return true;
  const el = await target(page, beat);
  if (el) await el.scrollIntoViewIfNeeded({ timeout: 2000 }).catch(() => {});
  await tick();
  return el;
}

const limitOf = beat => Math.min(15000, Math.max(3000, 2.5 * (beat.duration_ms || 4800)));

// Plays the beat to its end. `shots` are the times to photograph; `again` fires the trigger a second time at that moment.
async function play(run, beat, { shots = [], again = 0, take = null } = {}) {
  const { page, tick } = run;
  const el = await ready(run, beat);
  if (!el) return null;
  const zero = await page.evaluate(() => (window.__cap.zero = window.__cap.now));
  if (take) await take("before");
  await fire(run, beat, el);
  const wanted = [...shots];
  const limit = limitOf(beat);
  let state = { now: zero, quiet: 0, running: true };
  let repeated = !again, visited = beat.trigger !== "load";
  while (state.now - zero < limit) {
    state = await tick(state.now - zero < 2500 ? STEP : 2 * STEP);
    const t = state.now - zero;
    if (!visited && t >= 1100) {  // An entrance that has not begun by itself may be waiting for a visitor.
      visited = true;
      if (!(await page.evaluate(id => window.__cap.report(id).elements.some(e => e.start !== null), beat.id || null))) { await arrive(run); state = await tick(); }
    }
    if (!repeated && t >= again) { repeated = true; await fire(run, beat, el).catch(() => {}); }
    while (take && wanted.length && t >= wanted[0]) await take(`${wanted.shift()} ms`);
    if (repeated && !wanted.length && visited && state.quiet > (beat.id ? QUIET : 1600) && !state.running && t > (beat.duration_ms || (beat.id ? 0 : 2000)) * 0.5 + QUIET) break;
  }
  if (take) await take("at rest");
  const report = await page.evaluate(id => window.__cap.report(id), beat.id || null);
  for (const e of report.elements) { if (e.start !== null) e.start -= zero; if (e.end !== null) e.end -= zero; if (e.jump) e.jump.t -= zero; }
  return { ...report, limit, errors: run.errors };
}

// A scroll story: the same distance in equal steps, with time to catch up at each one.
async function playScroll(run, beat, { take = null, stops = 7 } = {}) {
  const { page, tick } = run;
  if (!(await ready(run, beat))) return null;
  const span = await page.evaluate(id => {
    const el = id && document.querySelector(`[data-motion-trigger~="${CSS.escape(id)}"], [data-motion~="${CSS.escape(id)}"]`);
    const max = document.documentElement.scrollHeight - innerHeight;
    if (!el) return id ? null : [0, max];
    const r = el.getBoundingClientRect();
    return [Math.max(0, r.top + scrollY - innerHeight), Math.min(max, Math.max(r.bottom + scrollY, r.top + scrollY + innerHeight * 0.2))];
  }, beat.id || null);
  if (!span) return { found: 0, elements: [], covered: [], errors: run.errors };
  const covered = [];
  for (let i = 0; i < stops; i++) {
    const y = span[0] + ((span[1] - span[0]) * i) / (stops - 1);
    for (let k = 1; k <= 4; k++) { await page.evaluate(top => scrollTo({ top, behavior: "instant" }), y - ((span[1] - span[0]) / (stops - 1)) * (1 - k / 4) * (i ? 1 : 0)); await tick(32); }
    for (let k = 0; k < 40; k++) if ((await tick(32)).quiet > 160) break;
    if (take) await take(`scroll ${Math.round((100 * i) / (stops - 1))}%`);
    covered.push(...(await page.evaluate(id => window.__cap.report(id).covered, beat.id || null)));
  }
  const report = await page.evaluate(id => window.__cap.report(id), beat.id || null);
  return { ...report, elements: report.elements.map(e => ({ ...e, jump: null })), covered: beat.id ? covered.slice(0, 4) : [], errors: run.errors };
}

// ------------------------------------------------------------------ judging
const near = (a, b) => a && b && a.slice(0, 4).every((v, i) => Math.abs(v - b[i]) <= 6) && Math.abs(a[4] - b[4]) <= 0.1;
const sameRest = (a, b) => a.elements.length === b.elements.length && a.elements.every((e, i) => e.loop || near(e.rest, b.elements[i].rest));

function judge(beat, device, main, extra) {
  const issues = [];
  const add = (rule, severity, message) => issues.push({ rule, severity, beat: beat.id || beat.trigger, device, message });
  const moving = main.elements.filter(e => e.changes > 0 || (e.canvas && main.draws > 0));
  const timed = moving.filter(e => e.start !== null);  // What a canvas draws inside has no times.
  if (beat.id && !main.found) { add("motion.missing", "P0", `No element has data-motion="${beat.id}"`); return issues; }
  if (beat.id && !moving.length) add("motion.missing", "P0", `"${beat.id}" is in the page but nothing in it moves`);
  for (const c of main.covered.slice(0, 3)) add("motion.covers_content", "P0", `When it ends, ${c.by} hides ${c.px}px of the text "${c.text}"`);
  for (const e of main.elements.filter(x => x.jump && !x.loop).slice(0, 2)) add("motion.jump", "P1", `${e.name} jumps ${e.jump.px}px in one frame at ${e.jump.t} ms`);
  if (beat.duration_ms && !["scroll", "drag", "pointer"].includes(beat.trigger) && timed.length && !main.endless) {
    const took = Math.max(...timed.map(e => e.end || 0)) - Math.min(...timed.map(e => e.start)) + STEP;
    if (Math.abs(took - beat.duration_ms) > Math.max(150, 0.4 * beat.duration_ms)) add("motion.duration", "P1", `It takes ${took} ms and the design says ${beat.duration_ms} ms`);
  }
  if (extra.pointer === "none") add("motion.no_reaction", "P0", "The pointer crossed it and nothing in the picture changed because of it");
  if (extra.pointer === "calm-none") add("motion.reduced_dead", "P0", "With reduced motion, which many people have on without knowing, the pointer no longer changes anything: the page looks broken");
  if (extra.pointer === "unsure") add("motion.unsure", "P2", "It moves so much by itself that it cannot be told whether it answers the pointer. Look at it yourself");
  for (const message of main.errors.slice(0, 2)) add("motion.error", "P0", message);
  if (beat.id && extra.twice && extra.start && main.elements.length && !sameRest(extra.twice, main) && !sameRest(extra.twice, extra.start)) {
    add("motion.interrupt", "P0", "Triggering it twice quickly leaves it in a state that is neither the start nor the end");
  }
  // It ends well, but on the way it leaps: a keyframe that starts from its first frame and not from where the element is. Playing it again is not that.
  const toggles = extra.twice && extra.start && !sameRest(extra.start, main) && sameRest(extra.twice, extra.start);
  const leap = toggles && !main.elements.some(e => e.jump) && extra.twice.elements.find(e => e.jump && !e.loop && Math.abs(e.jump.t - extra.again) <= 4 * STEP);
  if (beat.id && leap) add("motion.interrupt", "P1", `Triggered again halfway, ${leap.name} jumps ${leap.jump.px}px instead of turning around from where it is`);
  if (extra.reduced) {
    const far = r => Math.max(0, ...r.elements.filter(e => e.glide >= 4).map(e => e.travel));
    if (far(main) > 60 && far(extra.reduced) > 0.5 * far(main)) add("motion.reduced", "P1", `With reduced motion it still travels ${far(extra.reduced)}px`);
    if (extra.reduced.elements.some((e, i) => e.rest && e.rest[4] < 0.05 && main.elements[i]?.rest?.[4] > 0.5)) add("motion.reduced", "P0", "With reduced motion part of the content stays invisible");
  }
  if (extra.offscreen) add("motion.offscreen", "P1", extra.offscreen);
  if (extra.jank) add("motion.jank", extra.jank.fps < 30 ? "P0" : "P1", `${extra.jank.fps} frames per second on this computer's GPU, ${extra.jank.late}% of them late`);
  return issues;
}

async function strip(browser, frames, file) {
  const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
  const wide = frames[0].ratio > 0.8;
  const cells = frames.map(f => `<figure><img src="data:image/jpeg;base64,${f.data.toString("base64")}"><figcaption>${f.label}</figcaption></figure>`);
  await page.setContent(`<!doctype html><style>body{margin:0;padding:8px;background:#777;font:700 15px sans-serif}main{display:grid;gap:8px;grid-template-columns:repeat(${wide ? 4 : 8},1fr);align-items:start}
    figure{margin:0;background:#fff}img{display:block;width:100%}figcaption{padding:3px 6px}</style><main>${cells.join("")}</main>`);
  await page.locator("body").screenshot({ path: file, type: "jpeg", quality: 82 });
  await page.close();
}

// The part of the screen where the animation happens, with some air, so that the pictures show detail.
function region(report, viewport) {
  const boxes = report.elements.filter(e => e.changes > 0 && e.box[0] < 1e8).map(e => e.box);
  if (!boxes.length || viewport.width < 600) return undefined;
  let [l, t, r, b] = boxes.reduce((x, y) => [Math.min(x[0], y[0]), Math.min(x[1], y[1]), Math.max(x[2], y[2]), Math.max(x[3], y[3])]);
  const w = Math.max(560, (r - l) * 1.3), h = Math.max(350, (b - t) * 1.3, w * 0.5);
  if (w * h > 0.6 * viewport.width * viewport.height) return undefined;
  l = Math.max(0, Math.min(viewport.width - w, (l + r - w) / 2));
  t = Math.max(0, Math.min(viewport.height - h, (t + b - h) / 2));
  return { x: l, y: t, width: Math.min(w, viewport.width), height: Math.min(h, viewport.height - t) };
}

async function capture(browser, url, beat, device, viewport, out) {
  const scrolls = beat.trigger === "scroll", points = beat.trigger === "pointer";
  const film = (run, options) => (scrolls ? playScroll(run, beat, options) : points ? playPointer(run, beat, options) : play(run, beat, options));
  const once = async (options, fn) => {
    const run = await open(browser, url, { viewport, ...options });
    try { return await fn(run); } finally { await run.context.close(); }
  };
  const main = await once({}, run => film(run));
  if (!main && !beat.id) return { issues: [], strip: null };  // A design without a contract for its motion.
  if (!main) return { issues: [{ rule: "motion.missing", severity: "P0", beat: beat.id || beat.trigger, device, message: `Nothing to ${beat.trigger}: put data-motion-trigger="${beat.id || ""}" on the element that starts it` }], strip: null };
  if (beat.id ? !main.found : !main.moved) return { main, extra: {}, strip: null, end: null };  // Nothing to photograph.
  const moving = main.elements.filter(e => e.changes > 0 && !e.loop);
  const start = moving.length ? Math.max(0, Math.min(...moving.map(e => e.start))) : 0;
  const end = Math.max(...moving.map(e => e.end), beat.duration_ms || 1200);
  const shots = [STEP, ...[0.15, 0.35, 0.55, 0.8, 1].map(p => Math.round((start + (end - start) * p) / STEP) * STEP)];
  const frames = [];
  const clip = region(main, viewport);
  const taker = page => async label => {
    const size = clip || viewport;
    frames.push({ label, ratio: size.width / size.height, data: await page.screenshot({ type: "jpeg", quality: 78, clip }) });
  };
  const extra = {};
  const jobs = [once({}, run => film(run, { take: taker(run.page), ...(scrolls || points ? {} : { shots }) }))];
  if (device === "desktop") {
    jobs.push(once({ reduced: true }, run => film(run)).then(r => { extra.reduced = r; }));
    if (points && beat.id) {
      jobs.push(answers(browser, once, beat).then(r => { extra.pointer = r; }));
    }
    if (beat.trigger === "click") {
      extra.again = Math.max(80, Math.round(end * 0.4));
      jobs.push(once({}, run => play(run, beat, { again: extra.again })).then(r => { extra.twice = r; }));
      jobs.push(once({}, async run => { await ready(run, beat); return run.page.evaluate(id => window.__cap.report(id), beat.id || null); }).then(r => { extra.start = r; }));
    }
  }
  await Promise.all(jobs);
  const file = `motion_${device}_${(beat.id || beat.trigger).replace(/[^\w-]+/g, "_")}.jpg`;
  if (frames.length) await strip(browser, frames, path.join(out, file));
  return { main, extra, strip: frames.length ? file : null, start, end };
}

// Real time, alone on the machine: is it smooth, and does it stop when nobody can see it?
async function live(browser, url, beat, gpu) {
  const extra = {};
  const run = await open(browser, url, { viewport: DESKTOP, clock: false });
  const { page } = run;
  try {
    await page.goto(url, { waitUntil: "load", timeout: 30000 });
    if (beat.trigger !== "load") await page.waitForTimeout(1200);
    const ms = Math.min(4000, Math.max(900, beat.duration_ms || 2500));
    const el = beat.trigger === "load" || beat.trigger === "scroll" ? true : await target(page, beat);
    if (gpu && el) {
      const watching = page.evaluate(n => window.__cap.frames(n), ms);
      if (beat.trigger === "scroll") for (let i = 0; i < 20; i++) { await page.mouse.wheel(0, 160); await page.waitForTimeout(ms / 25); }
      else if (beat.trigger === "pointer") for (let i = 0; i < ms / 16; i++) { const a = i / 18; await page.mouse.move(DESKTOP.width * (0.5 + 0.35 * Math.cos(a)), DESKTOP.height * (0.5 + 0.35 * Math.sin(1.7 * a))); await page.waitForTimeout(8); }
      else if (beat.trigger !== "load") await fire({ page, tick: () => page.waitForTimeout(12) }, beat, el);
      const gaps = await watching;
      const fps = Math.round(1000 / (gaps.reduce((a, b) => a + b, 0) / gaps.length));
      const late = Math.round((100 * gaps.filter(g => g > 25).length) / gaps.length);
      if (fps < 50 && late > 15) extra.jank = { fps, late };
    }
    await page.waitForTimeout(300);
    const gone = await page.evaluate(async () => {
      const canvas = window.__cap.canvas;
      const room = document.documentElement.scrollHeight - innerHeight;
      if (!canvas || room < 50) return null;
      const spots = [0, room].filter(y => { scrollTo({ top: y, behavior: "instant" }); const r = canvas.getBoundingClientRect(); return r.bottom < 0 || r.top > innerHeight; });
      if (!spots.length) return null;
      scrollTo({ top: spots[0], behavior: "instant" });
      await new Promise(r => setTimeout(r, 400));
      const before = window.__cap.draws;
      await new Promise(r => setTimeout(r, 600));
      return window.__cap.draws - before;
    });
    if (gone > 6) extra.offscreen = `The canvas keeps drawing when it is off screen (${gone} draws in 0.6 s)`;
  } finally { await run.context.close(); }
  return extra;
}

// Does it hold on a large screen when the processor has to draw it? Gives the page time to lower its own quality first.
async function plain(url) {
  const browser = await launchPlain();
  if (!browser) return null;
  try {
    if (!(await smooth(browser))) return null;  // This computer is busy: nobody could tell.
    const context = await browser.newContext({ viewport: { width: 1920, height: 1080 } });
    await context.addInitScript(pageScript);
    const page = await context.newPage();
    await page.goto(url, { waitUntil: "load", timeout: 30000 });
    for (let i = 0; i < 40; i++) { await page.mouse.move(700 + 12 * i, 420 + 90 * Math.sin(i / 6)); await page.waitForTimeout(75); }
    let best = 0;
    for (let turn = 0; turn < 3 && best < 45; turn++) {
      const watching = page.evaluate(() => window.__cap.frames(2000));
      for (let i = 0; i < 24; i++) { await page.mouse.move(1180 - 20 * i, 420 + 90 * Math.sin(i / 6)); await page.waitForTimeout(60); }
      const gaps = await watching;
      best = Math.max(best, Math.round(1000 / (gaps.reduce((a, b) => a + b, 0) / gaps.length)));
    }
    // A page is blamed only if an empty one still runs well right after it: something else may have started meanwhile.
    return best >= 45 || (await smooth(browser)) ? best : null;
  } catch { return null; } finally { await browser.close().catch(() => {}); }
}

// Leaves the tab and comes back five times, as the browser does it: while it is hidden no frame is delivered, and what was asked for waits.
async function returns(browser, url) {
  const context = await browser.newContext({ viewport: DESKTOP });
  try {
    const page = await context.newPage();
    await page.goto(url, { waitUntil: "load", timeout: 30000 });
    await page.waitForTimeout(800);
    return await page.evaluate(async () => {
      const native = window.requestAnimationFrame.bind(window), wait = ms => new Promise(r => setTimeout(r, ms));
      let asked = 0, hidden = false, held = [];
      const wrap = cb => native(t => (hidden ? held.push(cb) : cb(t)));
      window.requestAnimationFrame = cb => { asked += 1; return wrap(cb); };
      const perFrame = async () => { let n = 0; const from = asked; await new Promise(r => native(function f() { (n += 1) < 24 ? native(f) : r(); })); return (asked - from) / n; };
      await wait(100);
      const before = await perFrame();
      for (const [name, value] of [["hidden", () => hidden], ["visibilityState", () => (hidden ? "hidden" : "visible")]]) Object.defineProperty(document, name, { get: value, configurable: true });
      for (let i = 0; i < 5; i++) {
        hidden = true;
        document.dispatchEvent(new Event("visibilitychange"));
        await wait(80);
        hidden = false;
        document.dispatchEvent(new Event("visibilitychange"));
        held.splice(0).forEach(wrap);
        await wait(80);
      }
      return { before, after: await perFrame() };
    });
  } catch { return null; } finally { await context.close(); }
}

// Smoothness is only judged when an empty page is smooth, so a busy computer is not the author's fault.
async function smooth(browser) {
  const page = await browser.newPage();
  await page.evaluate(pageScript);
  const gaps = await page.evaluate(() => window.__cap.frames(500));
  await page.close();
  return gaps.filter(g => g > 25).length / gaps.length < 0.1;
}

async function main() {
  const { url, out, beats } = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  const { browser, renderer, real: card } = await launch();
  const gpu = card && await smooth(browser);
  const result = { renderer, gpu, plain: null, issues: [], strips: [], beats: [] };
  let drawn = false;
  try {
    for (const beat of beats) {
      const [desktop, mobile] = await Promise.all([capture(browser, url, beat, "desktop", DESKTOP, out),
        ["hover", "pointer"].includes(beat.trigger) ? null : capture(browser, url, beat, "mobile", MOBILE, out)]);
      const real = desktop.main ? await live(browser, url, beat, gpu) : {};
      drawn = drawn || desktop.main?.draws > 20;
      for (const [device, got] of [["desktop", desktop], ["mobile", mobile]]) {
        if (!got) continue;
        result.issues.push(...(got.issues || judge(beat, device, got.main, device === "desktop" ? { ...got.extra, ...real } : {})));
        if (got.strip) result.strips.push(got.strip);
      }
      result.beats.push({ id: beat.id, trigger: beat.trigger, ms: desktop.end, moved: Boolean(desktop.main?.moved), elements: desktop.main?.elements.slice(0, 8) });
    }
    if (drawn) {  // A canvas that never rests: it must hold on any computer, and for as long as the tab is open.
      const loops = await returns(browser, url);
      if (loops && loops.after - loops.before >= 3) {
        result.issues.push({ rule: "motion.extra_loops", severity: "P0", beat: beats[0].id || "page", device: "desktop",
          message: `Each time the person comes back to the tab another loop starts: from ${loops.before.toFixed(0)} to ${loops.after.toFixed(0)} per frame after five visits` });
      }
      result.plain = await plain(url);
      if (result.plain !== null && result.plain < 45) {
        result.issues.push({ rule: "motion.slow_without_gpu", severity: result.plain < 25 ? "P0" : "P1", beat: beats[0].id || "page", device: "desktop",
          message: `${result.plain} frames per second on a 1920 px screen when hardware acceleration is off, as many people have it without knowing` });
      }
    }
  } finally { await browser.close(); }
  fs.writeFileSync(path.join(out, "motion.json"), JSON.stringify(result, null, 1));
}

main().catch(e => { console.error(e.stack); process.exitCode = 1; });
