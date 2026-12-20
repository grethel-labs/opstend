// Screenshots of the demo for the README. Start `uv run opstend demo` first.
// Light and dark variants are written for the pictures the README shows with <picture>.
import { mkdir } from "node:fs/promises";
import { chromium } from "@playwright/test";
import { shots } from "./screenshot-shots.mjs";

const base = process.env.OPSTEND_URL ?? "http://127.0.0.1:8080";
const out = new URL("../../docs/screenshots/", import.meta.url).pathname;
await mkdir(out, { recursive: true });
const browser = await chromium.launch();

for (const [scheme, suffix] of [["light", ""], ["dark", "-dark"]]) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, colorScheme: scheme, locale: "en-US" });
  for (const [name, path, wait, action, both] of shots) {
    if (scheme === "dark" && !both) continue;
    const page = await context.newPage();
    await page.goto(base + "/#" + path);
    await page.waitForTimeout(wait);
    if (action) await action(page);
    await page.screenshot({ path: `${out}${name}${suffix}.png` });
    await page.close();
  }
  await context.close();
}
await browser.close();
console.log(`screenshots in ${out}`);
