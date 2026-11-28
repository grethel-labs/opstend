// Screenshots of the demo for the README. Start `uv run opstend demo` first.
// Light and dark variants are written for the pictures the README shows with <picture>.
import { mkdir } from "node:fs/promises";
import { chromium } from "@playwright/test";

const base = process.env.OPSTEND_URL ?? "http://127.0.0.1:8080";
const out = new URL("../../docs/screenshots/", import.meta.url).pathname;
await mkdir(out, { recursive: true });
const browser = await chromium.launch();

async function zorec(page, question, wait = 4000) {
  await page.getByRole("button", { name: /Zorec/ }).first().click();
  await page.locator("#zorec-q").fill(question);
  await page.keyboard.press("Enter");
  await page.waitForTimeout(wait);
}

const shots = [
  // name, path, wait, action, both themes
  ["operations", "/", 1500, null, true],
  ["topology", "/network/topology?layers=physical,network", 6000, null, true],
  ["zorec", "/network", 1500, (p) => zorec(p, "Erreicht laptop-anna den drucker?"), true],
  ["install", "/apps/install/jellyfin", 1500, async (p) => {
    for (let i = 0; i < 4; i++) {
      await p.getByRole("button", { name: "Weiter" }).click();
      await p.waitForTimeout(500);
    }
    await p.waitForTimeout(3000);
  }, false],
  ["ai", "/settings?tab=ai", 1500, null, false],
  ["console", "/console?target=host%3Alinux%3Anuc-c&label=nuc-c", 1500, async (p) => {
    await p.locator(".console-term").click();
    await p.keyboard.type("systemctl --failed\r");
    await p.waitForTimeout(600);
    await p.keyboard.type("podman ps\r");
    await p.waitForTimeout(800);
  }, false],
  ["cluster", "/cluster", 1200, null, false],
];
for (const [scheme, suffix] of [["light", ""], ["dark", "-dark"]]) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, colorScheme: scheme, locale: "de-DE" });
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
