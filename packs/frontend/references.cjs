// Photographs real sites for study, one image and one line of facts each, and lays them out in contact sheets.
// Usage: node references.cjs config.json   { sites: [{id, url}], out, sheets: [{file, items: [{id, label, image}]}], limitMs }
const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");

const config = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const WORKERS = 6;
const deadline = Date.now() + (config.limitMs || 90000);

// Consent layers hide the design. They are taken out of the picture, never accepted.
function hideOverlays() {
  const names = /cookie|consent|gdpr|onetrust|didomi|usercentrics|osano|truste/i;
  const hide = el => el.style.setProperty("display", "none", "important");
  for (const el of document.querySelectorAll("body *")) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || el.querySelector("nav, h1, main")) continue;
    const id = `${el.id} ${typeof el.className === "string" ? el.className : ""} ${el.getAttribute("aria-label") || ""}`;
    if (names.test(id)) { hide(el); continue; }
    if (!/fixed|sticky|absolute/.test(getComputedStyle(el).position) && el.getAttribute("role") !== "dialog") continue;
    const says = el.innerText || "";
    if (says.length < 900 && /cookies?\b/i.test(says)) hide(el);
  }
  document.documentElement.style.overflow = document.body.style.overflow = "";
}

function facts() {
  const css = el => getComputedStyle(el);
  const seen = el => { const r = el.getBoundingClientRect(); return r.width > 4 && r.height > 4 && r.top < innerHeight && r.bottom > 0; };
  const font = el => css(el).fontFamily.split(",")[0].replace(/["']/g, "").trim();
  const hex = c => {
    const v = (c.match(/rgba?\(([^)]+)\)/) || [])[1];
    if (!v) return null;
    const [r, g, b, a = "1"] = v.split(/[\s,/]+/).filter(Boolean);
    return Number(a) < 0.5 ? null : "#" + [r, g, b].map(n => Math.round(Number(n)).toString(16).padStart(2, "0")).join("").toUpperCase();
  };
  const heads = [...document.querySelectorAll("h1, h2, h3, p, div, span")].filter(e => seen(e) && [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim().length > 3));
  const big = heads.sort((a, b) => parseFloat(css(b).fontSize) - parseFloat(css(a).fontSize))[0];
  const body = [...document.querySelectorAll("p")].find(seen) || document.body;
  const button = [...document.querySelectorAll("a, button")].filter(seen).find(e => hex(css(e).backgroundColor) && e.getBoundingClientRect().height > 26);
  let canvas = document.elementFromPoint(12, innerHeight / 2);
  while (canvas && !hex(css(canvas).backgroundColor)) canvas = canvas.parentElement;
  const out = [];
  if (big) out.push(`display ${font(big)} ${Math.round(parseFloat(css(big).fontSize))}px/${css(big).fontWeight}, tracking ${css(big).letterSpacing}`);
  out.push(`body ${font(body)} ${Math.round(parseFloat(css(body).fontSize))}px`);
  out.push(`canvas ${canvas ? hex(css(canvas).backgroundColor) : "#FFFFFF"}`);
  if (button) out.push(`button ${hex(css(button).backgroundColor)} radius ${css(button).borderTopLeftRadius}`);
  const moving = document.getAnimations().filter(a => a.playState === "running").length;
  out.push(`${moving} animations running`);
  return out.join("; ");
}

async function capture(browser, site) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-US" });
  try {
    const page = await context.newPage();
    const answer = await page.goto(site.url, { waitUntil: "domcontentloaded", timeout: 25000 });
    if (!answer || answer.status() >= 400) return { id: site.id, error: `HTTP ${answer ? answer.status() : "?"}` };
    await page.waitForLoadState("load", { timeout: 8000 }).catch(() => {});
    await page.waitForTimeout(3000);
    await page.evaluate(hideOverlays).catch(() => {});
    const note = await page.evaluate(facts).catch(() => "");
    const words = await page.evaluate(() => document.body.innerText.slice(0, 400));
    if (/verify you are human|checking your browser|access denied|just a moment/i.test(words)) return { id: site.id, error: "blocked" };
    const file = path.join(config.out, `${site.id}.jpg`);
    await page.screenshot({ path: file, type: "jpeg", quality: 72, timeout: 15000 });
    return { id: site.id, facts: note.slice(0, 260) };
  } catch (e) {
    return { id: site.id, error: e.message.split("\n")[0].slice(0, 160) };
  } finally {
    await context.close().catch(() => {});
  }
}

const escape = text => String(text).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

async function sheet(browser, { file, items }) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const cells = items.map(i => {
    const type = /\.png$/i.test(i.image) ? "png" : /\.webp$/i.test(i.image) ? "webp" : "jpeg";
    return `<figure><img src="data:image/${type};base64,${fs.readFileSync(i.image).toString("base64")}"><figcaption>${escape(i.label)}</figcaption></figure>`;
  });
  await page.setContent(`<!doctype html><style>body{margin:0;padding:10px;background:#777;font:700 17px sans-serif}main{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
    figure{margin:0;background:#fff}img{display:block;width:100%;height:290px;object-fit:cover;object-position:top}figcaption{padding:4px 8px}</style><main>${cells.join("")}</main>`);
  await page.locator("body").screenshot({ path: file, type: "jpeg", quality: 78 });
  await page.close();
}

async function main() {
  const browser = await chromium.launch();
  const results = [];
  try {
    const queue = [...(config.sites || [])];
    await Promise.all(Array.from({ length: WORKERS }, async () => {
      while (queue.length && Date.now() < deadline) results.push(await capture(browser, queue.shift()));
    }));
    for (const item of config.sheets || []) await sheet(browser, item);
  } finally {
    await browser.close();
  }
  fs.writeFileSync(process.argv[2].replace(/\.json$/, ".result.json"), JSON.stringify(results));
}

main().catch(e => { console.error(e.message); process.exitCode = 1; });
