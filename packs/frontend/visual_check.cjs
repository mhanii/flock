// Opens each route on desktop and mobile, takes screenshots and audits the rendered page.
const { launch } = require("./browser.cjs");
const fs = require("node:fs");
const path = require("node:path");

const { base, routes, out, design, quick = false, moving = false } = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const DEVICES = [["desktop", 1440, 900], ["mobile", 390, 844]];
const WIDE = ["wide", 1920, 1080];  // What many people have on their desk, and where a timid layout leaves two empty margins.

function expectedFonts() {
  if (!design) return [];
  const line = fs.readFileSync(design, "utf8").match(/Font pairing:\s*([^\n]+)/i);
  return line ? [...new Set([...line[1].matchAll(/`([^`]+)`/g)].map(m => m[1].trim()))] : [];
}

function axeBuilder() {
  try {
    const mod = require("@axe-core/playwright");
    return mod.default || mod.AxeBuilder;
  } catch {
    return null;
  }
}

// Helpers shared by the audits that run inside the page.
function pageHelpers() {
  window.__flock = {
    visible(el) {
      const s = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return s.display !== "none" && s.visibility !== "hidden" && Number(s.opacity) > 0.01 && r.width > 1 && r.height > 1;
    },
    name(el) {
      const id = el.id ? "#" + el.id : "";
      const cls = !id && typeof el.className === "string" && el.className.trim() ? "." + el.className.trim().split(/\s+/)[0] : "";
      const text = (el.innerText || el.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 24);
      return el.tagName.toLowerCase() + id + cls + (text ? ` "${text}"` : "");
    },
    transparent(color) {
      const parts = (color.match(/rgba?\(([^)]+)\)/) || [, ""])[1].split(/[\s,/]+/).filter(Boolean);
      return color === "transparent" || (parts.length === 4 && Number(parts[3]) < 0.1);
    },
  };
}

// Somebody arrives: they look for a moment and move the pointer, which some pages wait for. It ends where it covers nothing.
async function arrive(page, width, height) {
  await page.waitForTimeout(moving ? 1100 : 100);
  for (let i = 0; i <= 10; i++) { await page.mouse.move(width * (0.35 + 0.03 * i), height * (0.6 - 0.02 * i)); await page.waitForTimeout(moving ? 30 : 5); }
  await page.mouse.move(width - 2, height * 0.5);
}

// Lazy images and reveal-on-scroll content need a visit before the full-page image.
async function scrollThrough(page) {
  await page.evaluate(async () => {
    const pause = ms => new Promise(r => setTimeout(r, ms));
    const step = innerHeight * 0.8;
    for (let y = 0, n = 0; y < document.documentElement.scrollHeight && n < 25; y += step, n++) {
      scrollTo({ top: y, behavior: "instant" });
      await pause(70);
    }
    const pending = [...document.images].filter(i => !i.complete);
    await Promise.race([Promise.all(pending.map(i => new Promise(r => { i.onload = i.onerror = r; }))), pause(4000)]);
    scrollTo({ top: 0, behavior: "instant" });
    await pause(120);
  });
}

function auditLayout() {
  const { visible, name } = window.__flock;
  const result = { over: 0, overflow: [], brokenImages: [], clipped: [], overlaps: [], touchTargets: [], missingViewport: false };
  const width = document.documentElement.clientWidth;
  // What matters is whether a visitor can drag the page sideways, not whether something sticks out of it. One pixel is rounding.
  const root = getComputedStyle(document.documentElement).overflowX, held = root === "visible" ? getComputedStyle(document.body).overflowX : root;
  if (!["hidden", "clip"].includes(held) && document.documentElement.scrollWidth > width + 1) {
    const scrolls = el => {
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        if (getComputedStyle(p).overflowX !== "visible") return true;
      }
      return false;
    };
    const wide = [...document.body.querySelectorAll("*")].filter(el => visible(el) && el.getBoundingClientRect().right > width + 1 && !scrolls(el));
    // The deepest elements are the cause; their parents only follow.
    const causes = wide.filter(el => !wide.some(other => other !== el && el.contains(other)));
    result.overflow = causes.slice(0, 5).map(el => `${name(el)} (${Math.round(el.getBoundingClientRect().right - width)}px over)`);
    if (!result.overflow.length) result.overflow = ["an element outside the normal flow, or a shadow, a pseudo-element or a transform"];
    result.over = Math.round(document.scrollingElement.scrollWidth - width);
  }
  result.missingViewport = !document.querySelector('meta[name="viewport"]');
  for (const img of document.images) {
    if (visible(img) && img.complete && img.naturalWidth === 0) result.brokenImages.push(img.getAttribute("src") || "(no src)");
  }
  for (const el of document.querySelectorAll("h1, h2, h3, button, a, p, label")) {
    const s = getComputedStyle(el);
    if (visible(el) && s.overflowX === "hidden" && s.textOverflow !== "ellipsis" && el.scrollWidth > el.clientWidth + 4) result.clipped.push(name(el));
  }
  const controls = [...document.querySelectorAll('button, a[href], input:not([type="hidden"]), select, textarea, [role="button"]')].filter(visible);
  for (const [i, a] of controls.entries()) {
    const ra = a.getBoundingClientRect();
    for (const b of controls.slice(i + 1)) {
      if (a.parentElement !== b.parentElement || result.overlaps.length >= 8) continue;
      const rb = b.getBoundingClientRect();
      const x = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
      const y = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
      if (x > 0 && y > 0 && (x * y) / Math.min(ra.width * ra.height, rb.width * rb.height) > 0.25) result.overlaps.push(`${name(a)} and ${name(b)}`);
    }
    // Links inside a sentence are exempt, and a label extends the target of its checkbox.
    const inText = getComputedStyle(a).display === "inline" && a.closest("p, li, td, dd, blockquote");
    const label = /^(checkbox|radio)$/.test(a.type || "") && a.closest("label");
    const r = (label || a).getBoundingClientRect();
    if (!inText && (r.width < 43.5 || r.height < 43.5)) result.touchTargets.push(`${name(a)} ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  return result;
}

function auditSlop() {
  const { visible, transparent } = window.__flock;
  const issues = [];
  const add = (id, severity, detail) => issues.push({ id, severity, detail });
  const style = el => getComputedStyle(el);
  const isCard = el => {
    if (!/^(DIV|SECTION|ARTICLE|ASIDE|LI)$/.test(el.tagName)) return false;
    const s = style(el);
    const r = el.getBoundingClientRect();
    if (r.width < 80 || r.height < 48) return false;
    const sides = ["Top", "Right", "Bottom", "Left"].every(k => parseFloat(s[`border${k}Width`]) >= 1);
    return sides && !transparent(s.borderTopColor) && (parseFloat(s.borderTopLeftRadius) >= 4 || s.boxShadow !== "none");
  };

  const body = parseFloat(style(document.body).fontSize) || 16;
  const h1 = [...document.querySelectorAll("h1")].find(visible);
  if (h1 && parseFloat(style(h1).fontSize) / body < 1.45) {
    add("flat_heading_scale", "P1", `The h1 is ${style(h1).fontSize} and the body ${body}px: too close to create hierarchy`);
  }
  const gradient = [...document.querySelectorAll("h1, h2, h3, h1 *, h2 *")].find(h => visible(h)
    && (s => (s.webkitBackgroundClip || s.backgroundClip || "").includes("text") && transparent(s.webkitTextFillColor || s.color))(style(h)));
  if (gradient) add("gradient_heading_text", "P0", `Gradient text in "${gradient.innerText.trim().slice(0, 40)}"`);

  let depth = 0;
  for (const el of document.querySelectorAll("div, section, article, aside, li")) {
    if (!visible(el) || !isCard(el)) continue;
    let level = 1;
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) if (isCard(p)) level += 1;
    depth = Math.max(depth, level);
  }
  if (depth >= 3) add("nested_cards", "P1", `Bordered boxes nested ${depth} levels deep`);

  const pills = [...document.querySelectorAll("h2, h3")].filter(h => {
    const prev = h.previousElementSibling;
    if (!visible(h) || !prev || !visible(prev)) return false;
    const r = prev.getBoundingClientRect();
    const text = (prev.innerText || "").trim().length;
    return parseFloat(style(prev).borderTopLeftRadius) >= 12 && r.height <= 34 && r.width <= 260 && text > 0 && text <= 32;
  }).length;
  if (pills >= 3) add("eyebrow_pill_spam", "P1", `${pills} section headings with a pill label above`);

  for (const grid of document.querySelectorAll("div, section, ul")) {
    if (!visible(grid) || style(grid).display !== "grid") continue;
    const kids = [...grid.children].filter(k => visible(k) && isCard(k));
    if (kids.length < 3 || style(grid).gridTemplateColumns.split(/\s+/).length < 3) continue;
    const sizes = kids.map(k => k.getBoundingClientRect());
    const same = sizes.every(r => Math.abs(r.width - sizes[0].width) <= 6 && Math.abs(r.height - sizes[0].height) <= 10);
    if (same && kids.every(k => k.querySelector("svg, i, .icon") && k.querySelector("h2, h3, h4") && k.querySelector("p"))) {
      add("uniform_bento_slop", "P1", `${kids.length} identical cards with icon, title and text`);
      break;
    }
  }

  const slow = [...document.querySelectorAll("button, a[href], input, select")].filter(el => visible(el)
    && Math.max(...style(el).transitionDuration.split(",").map(v => parseFloat(v) * (v.trim().endsWith("ms") ? 0.001 : 1))) > 0.5);
  if (slow.length) add("slow_ui_transition", "P1", `${slow.length} controls with a transition over 0.5s`);
  return issues;
}

// How much of a large screen the page uses, and what it offers twice at the same time.
function auditSpace() {
  const { visible, name } = window.__flock;
  const width = document.documentElement.clientWidth;
  let left = width, right = 0;
  for (const el of document.body.querySelectorAll("*")) {
    const own = [...el.childNodes].some(n => n.nodeType === 3 && n.data.trim());
    if (!visible(el) || !(own || /^(IMG|VIDEO|SVG|CANVAS|IFRAME)$/i.test(el.tagName))) continue;
    const r = el.getBoundingClientRect();
    if (r.bottom + scrollY <= 0) continue;  // A skip link waits above the page.
    if (el.tagName === "CANVAS" && getComputedStyle(el).position === "fixed" || el.closest('[aria-hidden="true"]') && r.width >= width * 0.98) continue;
    left = Math.min(left, Math.max(0, r.left));
    right = Math.max(right, Math.min(width, r.right));
  }
  const links = [...document.querySelectorAll("a[href], button")].filter(visible).map(el => {
    const r = el.getBoundingClientRect();
    return { el, fixed: Boolean(el.closest("header")) && getComputedStyle(el.closest("header")).position !== "static", y: r.top + scrollY,
      key: `${(el.innerText || el.getAttribute("aria-label") || "").trim().replace(/[^\p{L}\p{N}]+/gu, " ").trim().toLowerCase()}|${el.href || "button"}` };
  }).filter(l => !l.key.startsWith("|") && !l.key.endsWith("|button"));
  const twice = new Map();
  for (const [i, a] of links.entries()) for (const b of links.slice(i + 1)) {
    if (a.key === b.key && (a.fixed || b.fixed || Math.abs(a.y - b.y) < innerHeight)) twice.set(a.key, name(a.el));
  }
  return { used: right > left ? (right - left) / width : 1, duplicates: [...twice.values()].slice(0, 6) };
}

async function missingFonts(page, expected) {
  const loaded = await page.evaluate(async () => {
    await document.fonts.ready;
    // A declared font that this page does not use stays "unloaded", which is fine.
    return [...document.fonts].filter(f => f.status !== "error").map(f => f.family);
  });
  // next/font renames families to __Name_hash, and Fontsource adds suffixes such as "Variable".
  const flat = name => name.toLowerCase().replace(/^["']?_*/, "").replace(/[^a-z0-9]/g, "");
  return expected.filter(font => !loaded.some(name => flat(name).startsWith(flat(font))));
}

async function audit(page, Axe) {
  if (!Axe) return [];
  try {
    const { violations } = await new Axe({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    return violations.map(v => ({
      id: v.id, impact: v.impact || "minor", help: v.help, count: v.nodes.length,
      selectors: v.nodes.slice(0, 5).map(n => n.target.join(" ")),
    }));
  } catch (e) {
    return [{ id: "not-run", impact: "minor", help: `The accessibility check failed: ${e.message.slice(0, 160)}`, count: 0, selectors: [] }];
  }
}

// Empty results, an open dialog and form errors, when the page has them.
async function captureStates(page, prefix) {
  const shots = [];
  const shoot = async kind => {
    const file = `${prefix}_state_${kind}.png`;
    await page.waitForTimeout(200);
    await page.screenshot({ path: path.join(out, file), animations: "disabled" });
    shots.push(file);
  };
  const first = async selector => {
    const el = page.locator(selector).first();
    return (await el.count()) && (await el.isVisible()) ? el : null;
  };
  const attempt = async fn => { try { await fn(); } catch { /* The state is optional. */ } };

  await attempt(async () => {
    const trigger = await first('[data-testid="empty-state-trigger"]');
    const search = await first('[data-testid="search-input"], input[type="search"]');
    if (await first('[data-testid="empty-state"]')) return shoot("empty");
    if (trigger) {
      await trigger.click({ timeout: 2000 });
      return shoot("empty");
    }
    if (search) {
      const before = await search.inputValue();
      await search.fill("zzqxj no match");
      await shoot("empty");
      await search.fill(before);
    }
  });
  await attempt(async () => {
    const opener = await first('[data-testid="open-modal"], [data-testid="open-drawer"], button[aria-haspopup="dialog"]');
    if (!opener) return;
    await opener.click({ timeout: 2000 });
    await shoot("dialog");
    await page.keyboard.press("Escape");
  });
  await attempt(async () => {
    // Only forms that will reject an empty submit, so nothing is really sent.
    const form = await first('[data-testid="primary-form"], form:has(:invalid)');
    const submit = form && form.locator('button[type="submit"], button:not([type]), input[type="submit"]').first();
    if (!submit || !(await submit.count())) return;
    await submit.click({ timeout: 2000 });
    await page.waitForTimeout(150);
    if (await page.evaluate(() => Boolean(document.querySelector('[role="alert"], [aria-invalid="true"], :invalid')))) await shoot("form_error");
  });
  return shots;
}

// A compact accessibility tree on disk, for debugging without dumping the DOM into a prompt.
function outline() {
  const { visible } = window.__flock;
  const roles = { NAV: "navigation", HEADER: "banner", MAIN: "main", FOOTER: "contentinfo", H1: "heading 1", H2: "heading 2", H3: "heading 3",
    A: "link", BUTTON: "button", INPUT: "input", SELECT: "select", TEXTAREA: "textarea", TABLE: "table", DIALOG: "dialog", IMG: "image" };
  const lines = [];
  const walk = (el, depth) => {
    if (lines.length >= 160 || /^(SCRIPT|STYLE|SVG|NOSCRIPT)$/i.test(el.tagName)) return;
    const role = el.getAttribute("role") || roles[el.tagName];
    const shown = role && visible(el);
    if (shown) {
      const own = /^(navigation|banner|main|contentinfo|table)$/.test(role) ? "" : el.innerText;
      const label = (el.getAttribute("aria-label") || el.getAttribute("alt") || el.getAttribute("placeholder") || own || "").replace(/\s+/g, " ").trim().slice(0, 64);
      lines.push("  ".repeat(Math.min(depth, 6)) + `- ${role}${label ? ` ${JSON.stringify(label)}` : ""}`);
    }
    for (const child of el.children) walk(child, shown ? depth + 1 : depth);
  };
  walk(document.body, 0);
  return lines.join("\n") + "\n";
}

// Pictures of the page as a visitor sees it, with its animations. A full-page image would stretch a fixed background,
// so a page that has one is photographed screen by screen.
async function photograph(browser, url, prefix, device, width, height, whole) {
  const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "no-preference", hasTouch: device === "mobile" });
  try {
    const page = await context.newPage();
    await page.goto(url, { waitUntil: "load", timeout: 30000 });
    await page.waitForLoadState("networkidle", { timeout: 4000 }).catch(() => {});
    await arrive(page, width, height);
    await page.waitForTimeout(moving ? 1800 : 400);  // The entrance has finished.
    const first = `${prefix}_${device}.png`, all = `${prefix}_${device}_full.png`;
    await page.screenshot({ path: path.join(out, first), timeout: 20000 });
    await page.evaluate(pageHelpers);
    const space = await page.evaluate(auditSpace);
    if (!whole) return { screenshot: first, fullPage: null, space };
    const [total, behind] = await page.evaluate(() => [document.documentElement.scrollHeight, [...document.querySelectorAll("canvas, [data-motion]")].some(el => {
      for (let e = el; e && e !== document.body; e = e.parentElement) if (getComputedStyle(e).position === "fixed") return el.getBoundingClientRect().height >= innerHeight * 0.9;
      return false;
    })]);
    await scrollThrough(page);
    if (!behind) await page.screenshot({ path: path.join(out, all), fullPage: true, timeout: 20000 });
    else {
      const frames = [], stops = Math.min(8, Math.ceil(total / height));
      for (let i = 0; i < stops; i++) {
        await page.evaluate(y => scrollTo({ top: y, behavior: "instant" }), stops > 1 ? ((total - height) * i) / (stops - 1) : 0);
        await page.waitForTimeout(700);
        frames.push({ label: `screen ${i + 1} of ${stops}`, data: await page.screenshot({ type: "jpeg", quality: 80 }) });
      }
      await grid(browser, frames, all, width < 600 ? "repeat(4,1fr)" : "repeat(2,1fr)");
    }
    return { screenshot: first, fullPage: all, space };
  } finally { await context.close(); }
}

// What moves by itself while the page arrives as on a phone with bad coverage: nobody sees it on the author's computer.
async function shifts(browser, url, device, width, height) {
  const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "no-preference", hasTouch: device === "mobile" });
  try {
    await context.addInitScript(pageHelpers);
    await context.addInitScript(() => {
      window.__shifts = [];
      new PerformanceObserver(list => {
        for (const e of list.getEntries()) if (!e.hadRecentInput) {
          const moved = e.sources.map(s => (s.node?.nodeType === 3 ? s.node.parentElement : s.node)).filter(n => n?.tagName);
          window.__shifts.push({ value: e.value, moved: moved.map(window.__flock.name) });
        }
      }).observe({ type: "layout-shift", buffered: true });
    });
    const page = await context.newPage();
    const network = await context.newCDPSession(page);
    await network.send("Network.enable");
    await network.send("Network.setCacheDisabled", { cacheDisabled: true });
    await network.send("Network.emulateNetworkConditions", { offline: false, latency: 150, downloadThroughput: 200000, uploadThroughput: 90000 });
    await page.goto(url, { waitUntil: "load", timeout: 12000 }).catch(() => {});  // What has arrived by then is judged.
    await page.waitForTimeout(800);
    const seen = await page.evaluate(() => window.__shifts);
    const worst = seen.sort((a, b) => b.value - a.value);
    return { score: seen.reduce((sum, s) => sum + s.value, 0), moved: [...new Set(worst.flatMap(s => s.moved))].slice(0, 3) };
  } catch { return null; } finally { await context.close(); }
}

async function checkPage(browser, route, prefix, [device, width, height], fonts, Axe) {
  const url = new URL(route, base);
  if (url.origin !== new URL(base).origin) throw new Error(`Route outside the site: ${route}`);
  // axe refuses pages made with browser.newPage(), so the context is explicit.
  const context = await browser.newContext({ viewport: { width, height }, reducedMotion: "reduce", hasTouch: device === "mobile" });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  const errors = [];
  let recording = true;
  const record = (severity, message) => {
    if (recording && errors.length < 12 && !/favicon/.test(message)) errors.push({ severity, message: message.slice(0, 300) });
  };
  // Someone else's server failing is not a bug of this page.
  const own = target => (target.startsWith(url.origin) ? "P0" : "P1");
  page.on("pageerror", e => record("P0", e.message));
  page.on("console", m => { if (m.type() === "error" && !/Failed to load resource|WebSocket/.test(m.text())) record("P0", m.text()); });
  page.on("response", r => { if (r.status() >= 400) record(own(r.url()), `${r.status()} ${r.url()}`); });
  page.on("requestfailed", r => { if (r.failure()?.errorText !== "net::ERR_ABORTED") record(own(r.url()), `${r.failure()?.errorText} ${r.url()}`); });

  const check = { route, device, errors, screenshot: null, fullPage: null, states: [], overflow: [], brokenImages: [], clipped: [], overlaps: [],
    touchTargets: [], missingViewport: false, over: 0, missingFonts: [], domSlop: [], axe: [], space: null };
  try {
    await page.goto(url.href, { waitUntil: "load" });
    await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {});
    await page.evaluate(pageHelpers);
    check.missingFonts = await missingFonts(page, fonts);
    const [shots, shift] = await Promise.all([photograph(browser, url.href, prefix, device, width, height, true),
      shifts(browser, url.href, device, width, height), arrive(page, width, height)]);
    Object.assign(check, shots, { shift });
    await scrollThrough(page);
    const layout = await page.evaluate(auditLayout);
    Object.assign(check, layout, device === "desktop" ? { touchTargets: [], missingViewport: false } : {});
    check.domSlop = await page.evaluate(auditSlop);
    check.axe = await audit(page, Axe);
    fs.writeFileSync(path.join(out, `${prefix}_${device}_outline.txt`), await page.evaluate(outline));
    recording = false; // Errors caused by the probing below are not real.
    check.states = await captureStates(page, `${prefix}_${device}`);
  } catch (e) {
    recording = true;
    record("P0", `The page could not be checked: ${e.message}`);
  }
  await context.close();
  return check;
}

async function grid(browser, frames, file, columns) {
  const page = await browser.newPage({ viewport: { width: 1500, height: 900 } });
  const cells = frames.map(f => `<figure><img src="data:image/jpeg;base64,${f.data.toString("base64")}"><figcaption>${f.label}</figcaption></figure>`);
  await page.setContent(`<!doctype html><style>body{margin:0;padding:8px;background:#777;font:700 15px sans-serif}main{display:grid;gap:8px;grid-template-columns:${columns};align-items:start}
    figure{margin:0;background:#fff}img{display:block;width:100%;max-height:1500px;object-fit:cover;object-position:top}figcaption{padding:3px 6px}</style><main>${cells.join("")}</main>`);
  await page.locator("body").screenshot({ path: path.join(out, file), ...(file.endsWith(".png") ? { type: "png" } : { type: "jpeg", quality: 80 }) });
  await page.close();
}

// For the author: the first screen on both devices and the whole page, in one picture, as a visitor sees them.
async function look(browser, route) {
  const shots = [];
  for (const [device, width, height] of DEVICES) {
    const seen = await photograph(browser, new URL(route, base).href, "look", device, width, height, device === "desktop");
    const read = file => { const data = fs.readFileSync(path.join(out, file)); fs.unlinkSync(path.join(out, file)); return data; };
    shots.push({ label: device, data: read(seen.screenshot) });
    if (seen.fullPage) shots.push({ label: "whole page", data: read(seen.fullPage) });
  }
  const [desktop, whole, mobile] = shots;
  await grid(browser, [desktop, mobile, whole], "look.jpg", "2.6fr 0.75fr 1fr");
}

async function main() {
  if (quick) {
    const { browser } = await launch();
    try { await look(browser, routes[0]); } finally { await browser.close(); }
    return;
  }
  const fonts = expectedFonts();
  const Axe = axeBuilder();
  const { browser } = await launch();
  const checks = [];
  try {
    for (const [index, route] of routes.entries()) {
      const slug = route.replace(/[^A-Za-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 40) || "home";
      for (const device of DEVICES) checks.push(await checkPage(browser, route, `${index + 1}_${slug}`, device, fonts, Axe));
      // The large screen only adds what the others cannot show.
      const [wide, width, height] = WIDE;
      const seen = await photograph(browser, new URL(route, base).href, `${index + 1}_${slug}`, wide, width, height, false).catch(() => null);
      const desktop = checks[checks.length - 2];
      desktop.wide = seen && seen.screenshot;
      desktop.space = seen && { ...seen.space, duplicates: [...new Set([...(desktop.space?.duplicates || []), ...seen.space.duplicates])] };
    }
  } finally {
    await browser.close();
  }
  fs.writeFileSync(path.join(out, "checks.json"), JSON.stringify(checks));
}

main().catch(e => {
  console.error(e.message);
  process.exitCode = 1;
});
