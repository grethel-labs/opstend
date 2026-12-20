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
  ["zorec", "/network", 1500, (p) => zorec(p, "Does laptop-anna reach the printer?"), true],
  // The install has three steps (settings, where and how, check); a program with one variant starts at the first.
  ["install", "/apps/install/jellyfin", 1500, async (p) => {
    for (let i = 0; i < 2; i++) {
      await p.getByRole("button", { name: "Next" }).click();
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
  ["add-host", "/infra/add", 1200, async (p) => {
    await p.getByRole("button", { name: /In my network/ }).click();
    await p.getByTestId("candidates").getByText("raspi-cellar").waitFor();
    await p.waitForTimeout(800);
  }, false],
  // Adds an external host to the demo first, so the VPN page has something to show.
  ["vpn", "/infra/add", 1200, async (p) => {
    await p.getByRole("button", { name: /External host/ }).click();
    await p.locator('input[name="external-address"]').fill("10.20.10.57");
    await p.getByRole("button", { name: "Next" }).click();
    await p.getByRole("button", { name: "Yes, this is my host" }).click();
    await p.locator('input[name="ssh-password"]').fill("one-time-password");
    await p.getByRole("button", { name: "Add the host" }).click();
    await p.getByRole("link", { name: "Show the VPN" }).click({ timeout: 30_000 });
    await p.waitForTimeout(1500);
  }, false],
  ["move", "/apps/mqtt-broker", 2500, async (p) => {
    await p.getByRole("button", { name: "Move to another host" }).click();
    const dialog = p.getByTestId("move-dialog");
    await dialog.locator('input[name="move-host"]:not([disabled])').first().check();
    await dialog.locator('input[name="fixed-address"]').fill("10.20.10.60/24");
    await p.waitForTimeout(500);
  }, false],
  ["proxmox-clusters", "/infra/clusters", 1500, null, false],
];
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
