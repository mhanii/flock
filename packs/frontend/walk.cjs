// Goes through the page as a person does and films what single pictures miss: the passage from one section to the next, a jump from the
// menu, what opens when something is pressed, and the background alone, without a word to explain it.
const { launch } = require("./browser.cjs");
const fs = require("node:fs");
const path = require("node:path");

const { url, out, bare } = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const SIZE = { width: 1440, height: 900 };
const MAX = 5;  // Sections, and passages between them.

async function strip(browser, frames, file, columns = 3) {
  const page = await browser.newPage({ viewport: { width: 1800, height: 900 } });
  const cells = frames.map(f => `<figure><img src="data:image/jpeg;base64,${f.data.toString("base64")}"><figcaption>${f.label}</figcaption></figure>`);
  await page.setContent(`<!doctype html><style>body{margin:0;padding:8px;background:#777;font:700 16px sans-serif}main{display:grid;gap:8px;grid-template-columns:repeat(${columns},1fr)}
    figure{margin:0;background:#fff}img{display:block;width:100%}figcaption{padding:3px 6px}</style><main>${cells.join("")}</main>`);
  await page.locator("body").screenshot({ path: path.join(out, file), type: "jpeg", quality: 82 });
  await page.close();
  return file;
}

// Inside the page: its sections, in order, each with its place.
function sections() {
  const all = [...document.querySelectorAll("section, [data-section]")].filter(s => s.offsetHeight > innerHeight * 0.3 && !s.closest('[role="dialog"], dialog, [aria-hidden="true"]'));
  return all.filter(s => !all.some(o => o !== s && o.contains(s))).map(s => ({ top: Math.round(s.getBoundingClientRect().top + scrollY), height: s.offsetHeight,
    name: (s.id || s.querySelector("h1, h2")?.innerText || "").trim().slice(0, 30) }));
}

// Inside the page: how many letters of the screen can really be read now.
function readable() {
  let letters = 0;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const text = n.textContent.trim(), el = n.parentElement;
    if (!text || el.closest("header, nav, script, style, noscript")) continue;
    const range = document.createRange();
    range.selectNodeContents(n);
    const r = range.getBoundingClientRect();
    if (!r.width || r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) continue;
    let seen = getComputedStyle(el).visibility === "visible" ? 1 : 0;
    for (let e = el; e && seen > 0.3; e = e.parentElement) seen *= +getComputedStyle(e).opacity;
    if (seen > 0.3) letters += text.length;
  }
  return letters;
}

// Inside the page: the title of the section of a link when it is not there to read, or "".
function untitled(href) {
  const section = document.getElementById(decodeURIComponent(href.split("#")[1] || "")), title = section && section.querySelector("h1, h2");
  if (!title || !title.innerText.trim()) return "";
  let seen = getComputedStyle(title).visibility === "visible" ? 1 : 0;
  for (let e = title; e; e = e.parentElement) seen *= +getComputedStyle(e).opacity;
  const r = title.getBoundingClientRect();
  return seen > 0.5 && r.width && r.bottom > 0 && r.top < innerHeight ? "" : title.innerText.trim().slice(0, 40);
}

// Leaves only what is behind the page. Words that belong to the drawing stay; the words of the page go.
function onlyBackground() {
  const covers = e => { const r = e.getBoundingClientRect(); return r.width >= innerWidth * 0.95 && r.height >= innerHeight * 0.95; };
  const behind = [...document.querySelectorAll("canvas, svg")].filter(e => { for (let p = e; p && p !== document.body; p = p.parentElement) if (getComputedStyle(p).position === "fixed") return covers(e); return false; });
  if (!behind.length) return false;
  behind.forEach(e => e.setAttribute("data-flock-bare", ""));
  document.querySelectorAll("[data-motion]").forEach(e => { if (behind.some(b => e.contains(b)) || getComputedStyle(e).position === "fixed" && covers(e)) e.setAttribute("data-flock-bare", ""); });
  const style = document.createElement("style");
  style.id = "flock-bare";
  style.textContent = "body *{visibility:hidden!important}[data-flock-bare],[data-flock-bare] *{visibility:visible!important}";
  document.head.append(style);
  return true;
}

async function main() {
  const { browser } = await launch();
  const made = [], faults = [];
  try {
    // Many people scroll as soon as a page opens, before they move the pointer. One notch of the wheel must not leave them with nothing to read,
    // either because it was waiting for the pointer or because it goes out too soon.
    const hasty = await browser.newPage({ viewport: SIZE });
    // Chromium invents a movement at the corner when a page loads, and whoever has not touched the mouse yet does not make it.
    await hasty.addInitScript(() => { for (const type of ["pointermove", "mousemove", "pointerover", "mouseover"]) addEventListener(type, e => { if (!e.clientX && !e.clientY) e.stopImmediatePropagation(); }, true); });
    await hasty.goto(url, { waitUntil: "load", timeout: 30000 });
    await hasty.waitForTimeout(500);
    await hasty.mouse.wheel(0, 120);
    await hasty.waitForTimeout(1500);
    const first = await hasty.evaluate(readable), picture = await hasty.screenshot({ type: "jpeg", quality: 76 });
    await hasty.mouse.wheel(0, -400);
    for (let i = 0; i < 24; i++) { await hasty.mouse.move(500 + 16 * i, 380 + 60 * Math.sin(i / 3)); await hasty.waitForTimeout(18); }
    await hasty.waitForTimeout(2500);
    const later = await hasty.evaluate(readable);
    if (later > 40 && first < later * 0.4) {
      faults.push({ rule: "empty_start", severity: "P0", message: `One notch of the wheel right after opening leaves the first screen empty: ${first} letters can be read, and there were ${later}` });
      made.push(await strip(browser, [{ label: "one notch of the wheel at once, 1.5 s later", data: picture }, { label: "back at the top, after moving the pointer", data: await hasty.screenshot({ type: "jpeg", quality: 76 }) }], "walk_hasty.jpg", 2));
    }
    await hasty.close();

    const page = await browser.newPage({ viewport: SIZE });
    const shot = async label => ({ label, data: await page.screenshot({ type: "jpeg", quality: 76 }) });
    const go = y => page.evaluate(top => scrollTo({ top, behavior: "instant" }), y);
    const stir = async () => { for (let i = 0; i < 16; i++) { await page.mouse.move(760 + 16 * i, 380 + 70 * Math.sin(i / 3)); await page.waitForTimeout(18); } };
    await page.goto(url, { waitUntil: "load", timeout: 30000 });
    await page.waitForTimeout(1600);
    await stir();
    await page.waitForTimeout(2400);
    const parts = (await page.evaluate(sections)).slice(0, MAX);

    // From one section to the next, at the pace of a wheel.
    for (const [i, next] of parts.slice(1).entries()) {
      const from = Math.max(0, next.top - SIZE.height * 1.05), to = next.top, frames = [];
      await go(from);
      await page.waitForTimeout(700);
      for (let k = 0; k <= 5; k++) {
        for (let s = 1; s <= 8 && k; s++) { await go(from + ((to - from) * (k - 1 + s / 8)) / 5); await page.waitForTimeout(22); }
        frames.push(await shot(`${parts[i].name || i + 1} → ${next.name || i + 2}: ${k * 20}%`));
      }
      made.push(await strip(browser, frames, `walk_${i + 1}_scroll.jpg`));
    }

    // A jump from the menu, over the sections in between.
    const links = page.locator('nav a[href*="#"], header a[href*="#"]');
    const count = await links.count();
    if (count > 1 && parts.length > 2) {
      await go(0);
      await page.waitForTimeout(700);
      const link = links.nth(count - 1), name = (await link.innerText().catch(() => "")).trim();
      if (await link.isVisible()) {
        const frames = [await shot("menu: before")];
        await link.click({ timeout: 2000, noWaitAfter: true }).catch(() => {});
        const t0 = Date.now();
        for (const at of [150, 400, 750, 1200, 2200]) { await page.waitForTimeout(Math.max(0, at - (Date.now() - t0))); frames.push(await shot(`menu: ${name}, ${Date.now() - t0} ms`)); }
        made.push(await strip(browser, frames, "walk_menu.jpg"));
        // Wherever the menu takes them, the title of that place must be there to read.
        const lost = [];
        for (let i = 0; i < Math.min(count, MAX); i++) {
          await go(0);
          await page.waitForTimeout(600);
          if (!(await links.nth(i).isVisible())) continue;
          await links.nth(i).click({ timeout: 2000, noWaitAfter: true }).catch(() => {});
          await page.waitForTimeout(2300);
          const title = await page.evaluate(untitled, (await links.nth(i).getAttribute("href")) || "");
          if (title) lost.push(title);
        }
        if (lost.length) faults.push({ rule: "lost_title", severity: "P0", message: `After jumping from the menu the title of the section cannot be read: ${[...new Set(lost)].join(", ")}` });
      }
    }

    // What opens.
    const doors = page.locator('main button, section button, [data-testid="open-modal"]'), frames = [], seen = new Set();
    for (let i = 0; i < Math.min(await doors.count(), 24) && frames.length < 6; i++) {
      const door = doors.nth(i), name = (await door.innerText().catch(() => "")).trim().replace(/\s+/g, " ").slice(0, 40);
      if (!name || seen.has(name) || !(await door.isVisible().catch(() => false))) continue;
      seen.add(name);
      await door.scrollIntoViewIfNeeded({ timeout: 1000 }).catch(() => {});
      const open = () => page.evaluate(() => [...document.querySelectorAll('dialog[open], [role="dialog"], [aria-modal="true"]')].filter(d => { const s = getComputedStyle(d), r = d.getBoundingClientRect(); return s.visibility !== "hidden" && +s.opacity > 0.5 && s.display !== "none" && r.width > 200 && r.height > 150; }).length);
      const before = await open();
      await door.click({ timeout: 1000, noWaitAfter: true }).catch(() => {});
      await page.waitForTimeout(650);
      if ((await open()) > before) frames.push(await shot(`opened with "${name}"`));
      await page.keyboard.press("Escape");
      await page.waitForTimeout(320);
    }
    if (frames.length) made.push(await strip(browser, frames, "walk_open.jpg", 2));

    // The same page in a hand.
    const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, deviceScaleFactor: 1.5 });
    const small = await phone.newPage(), held = [];
    await small.goto(url, { waitUntil: "load", timeout: 30000 });
    await small.waitForTimeout(1200);
    await small.touchscreen.tap(195, 8).catch(() => {});
    await small.waitForTimeout(2400);
    const end = await small.evaluate(() => document.documentElement.scrollHeight - innerHeight);
    for (let k = 0; k < 6; k++) {
      await small.evaluate(y => scrollTo({ top: y, behavior: "instant" }), (end * k) / 5);
      await small.waitForTimeout(700);
      held.push({ label: `phone, ${k * 20}%`, data: await small.screenshot({ type: "jpeg", quality: 76 }) });
    }
    made.push(await strip(browser, held, "walk_phone.jpg", 6));
    await phone.close();

    // The background of each section, with nothing that says what it is.
    if (bare && (await page.evaluate(onlyBackground))) {
      for (const [i, part] of parts.entries()) {
        await go(part.top + Math.max(0, (Math.min(part.height, SIZE.height * 1.5) - SIZE.height) / 2));
        await page.waitForTimeout(500);
        await stir();
        await page.waitForTimeout(700);
        const file = `bare_${i + 1}.jpg`;
        await page.screenshot({ path: path.join(out, file), type: "jpeg", quality: 82 });
        made.push(file);
      }
    }
  } finally { await browser.close(); }
  fs.writeFileSync(path.join(out, "walk.json"), JSON.stringify(made));
  fs.writeFileSync(path.join(out, "walk_faults.json"), JSON.stringify(faults));
}

main().catch(e => { console.error(e.message); process.exitCode = 1; });
