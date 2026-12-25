// Starts Chromium with the computer's graphics card. By default it draws with the processor, and a page with a large shader never loads.
const { chromium } = require("playwright");

const GPU = process.platform === "win32" ? ["--use-angle=d3d11"] : process.platform === "linux" ? ["--use-angle=vulkan", "--enable-features=Vulkan"] : [];

// `real` is false when there is no usable graphics card and the processor draws.
async function launch() {
  for (const args of GPU.length ? [GPU, []] : [[]]) {
    const browser = await chromium.launch({ args }).catch(() => null);
    if (!browser) continue;
    const page = await browser.newPage();
    const renderer = await page.evaluate(() => {
      const gl = document.createElement("canvas").getContext("webgl");
      const info = gl && gl.getExtension("WEBGL_debug_renderer_info");
      return gl ? String(gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER)) : "";
    }).catch(() => "");
    await page.close().catch(() => {});
    const real = Boolean(renderer) && !/swiftshader|llvmpipe|software/i.test(renderer);
    if (real || !args.length) return { browser, renderer, real };
    await browser.close().catch(() => {});
  }
  throw new Error("Chromium does not open");
}

// The browser of someone with hardware acceleration off: the processor draws everything. More common than it seems, and nobody knows they have it.
const launchPlain = () => chromium.launch({ args: ["--disable-gpu", "--enable-unsafe-swiftshader"] }).catch(() => null);

module.exports = { launch, launchPlain };
