import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { contrast, smallTargets, sticksOut, zorecCovers, type Finding } from "./look-rules";
import { PAGES, settled } from "./pages";

// The rules of the look over every page, at five sizes, light and dark. What a page that has
// not moved yet still breaks is written down in look-findings.json with the package that
// repairs it. Nothing may be added there: a new finding is a fault, and one that is gone is
// taken off the list.
const SIZES = { pc: [1440, 900], tablet: [820, 1180], "tablet across": [1180, 820], phone: [390, 844], "phone across": [844, 390] } as const;
type Expected = Record<string, { by: string; findings: string[] }>;
/** What stands around every page. */
const FRAME = "every page";
const expected: Expected = JSON.parse(readFileSync(new URL("./look-findings.json", import.meta.url), "utf8"));

test("the checks find what they are for", async ({ page }) => {
  await page.setViewportSize({ width: 400, height: 700 });
  await page.setContent(`<body style="background: #fff; margin: 0">
    <button style="width: 30px; height: 50px">x</button><button class="fine" style="width: 44px; height: 44px">y</button>
    <label style="display: block; height: 44px"><input type="checkbox"> a box in its label</label>
    <p>A <a href="#x">link inside a sentence</a></p>
    <p class="pale" style="color: #999">pale</p><p class="large" style="color: #888; font-size: 24px">pale and large</p>
    <div style="background: rgb(0 0 0 / 50%)"><p class="half" style="color: #666">on a veil</p></div>
    <p class="tiny" style="font-size: 10px">tiny</p>
    <div class="tabbar" style="position: fixed; bottom: 0; width: 100%; height: 60px"></div>
    <div class="zorec-fab" style="position: fixed; bottom: 40px; right: 0; width: 80px; height: 80px"></div>
    <div style="width: 500px">wide</div>`);
  const where = (findings: Finding[]) => findings.map((finding) => finding.where);
  expect(where(await smallTargets(page))).toEqual(["button"]);
  expect(where(await contrast(page))).toEqual(["p.pale", "p.half", "p.tiny"]);
  expect(await zorecCovers(page)).toEqual([{ where: ".tabbar", what: "Zorec lies on 80 × 20 px of it" }]);
  expect(await sticksOut(page)).toEqual({ overflow: 100, out: ['div "wide" ends at 500 px'] });
});

test("the list of expected findings names only pages there are", () => {
  expect(Object.keys(expected).filter((path) => path !== FRAME && !PAGES.includes(path))).toEqual([]);
});

for (const path of PAGES)
  test(`${path} keeps the rules of the look`, async ({ page }) => {
    test.setTimeout(90_000);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await settled(page, path);
    const seen = new Map<string, string>();
    const note = (rule: string, at: string, findings: Finding[]) => {
      for (const { where, what } of findings) seen.set(`${rule} ${where}`, `${at}: ${what}`);
    };
    for (const [size, [width, height]] of Object.entries(SIZES)) {
      await page.setViewportSize({ width, height });
      for (const colorScheme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme });
        await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
        note("contrast", `${size}, ${colorScheme}`, await contrast(page));
      }
      note("target", size, await smallTargets(page));
      note("zorec", size, await zorecCovers(page));
      const { overflow, out } = await sticksOut(page);
      expect(overflow, `${size}: scrolls sideways`).toBeLessThanOrEqual(1);
      expect(out, `${size}: sticks out`).toEqual([]);
    }
    const lists = [expected[FRAME], expected[path]].filter(Boolean);
    const findings = lists.flatMap((list) => list.findings);
    const fresh = [...seen].filter(([finding]) => !findings.includes(finding)).map(([finding, example]) => `${finding} (${example})`);
    if (process.env.LOOK_FINDINGS) console.log(`FOUND ${JSON.stringify([path, [...seen]])}`);
    expect(fresh, "breaks a rule of the look").toEqual([]);
    expect(findings.filter((finding) => !seen.has(finding)), `gone: take it off look-findings.json (${lists.map((list) => list.by).join(", ")})`).toEqual([]);
  });
