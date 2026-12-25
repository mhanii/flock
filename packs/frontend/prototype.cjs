// Opens each sketch as the person will, and says whether it works and moves.
const { launch } = require("./browser.cjs");
const fs = require("node:fs");
const { pathToFileURL } = require("node:url");

async function look(browser, file) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(e.message.slice(0, 200)));
  let moved = false, last = null;
  const shot = async () => { const now = await page.screenshot({ timeout: 15000 }); moved = moved || Boolean(last && !last.equals(now)); last = now; };
  try {
    await page.goto(pathToFileURL(file).href, { waitUntil: "load", timeout: 20000 });
    for (let i = 0; i < 4; i++) { await shot(); await page.waitForTimeout(250); }
    const start = page.locator('[data-testid="demo-start"], [data-motion-trigger], button').first();
    if (!moved && await start.count()) { await start.click({ timeout: 2000 }).catch(() => {}); for (let i = 0; i < 3; i++) { await shot(); await page.waitForTimeout(200); } }
    if (!moved) {  // Being scrolled past is not an animation: what counts is what goes on after the scroll.
      await page.mouse.move(720, 450);
      await page.mouse.wheel(0, 700);
      await page.waitForTimeout(120);
      last = null;
      for (let i = 0; i < 3; i++) { await shot(); await page.waitForTimeout(200); }
    }
    if ((await page.evaluate(() => document.body.innerText.trim().length)) < 20) errors.push("The page is empty");
  } catch (e) { errors.push(String(e.message).split("\n")[0].slice(0, 200)); }
  await context.close();
  return { file, errors, moved };
}

(async () => {
  const { browser } = await launch();
  const out = [];
  try { for (const file of process.argv.slice(2)) out.push(await look(browser, file)); } finally { await browser.close(); }
  fs.writeSync(1, JSON.stringify({ sketches: out }) + "\n");
})().catch(e => { console.error(e.message); process.exitCode = 1; });
