import { expect, test, type Page } from "@playwright/test";
import { violations } from "./pages";

// Zorec's ten moods and sixteen poses, side by side on the demo page #/demo/zorec, and the
// moods in the app itself, where they follow from what the server says about the fleet.
test.use({ serviceWorkers: "block" });
// An answer that is still on its way when a test ends would fail the next one.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "wait" }));

const MOODS = ["quiet", "sleepy", "approval", "working", "maintenance", "warning", "critical", "offline", "recovered", "embarrassed"];

async function open(page: Page) {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/#/demo/zorec");
  await expect(page.locator(".zorec-ground svg.pen")).toHaveCount(MOODS.length);
}

/** The ground as grey values, 48 × 48: only the ring around the figure, so what he does himself does not count. */
const grey = (page: Page, png: Buffer) => page.evaluate(async (data) => {
  const image = new Image();
  image.src = `data:image/png;base64,${data}`;
  await image.decode();
  const canvas = new OffscreenCanvas(image.width, image.height).getContext("2d")!;
  canvas.drawImage(image, 0, 0);
  const { data: rgba } = canvas.getImageData(0, 0, image.width, image.height);
  return Array.from({ length: rgba.length / 4 }, (_, i) => 0.2126 * rgba[4 * i] + 0.7152 * rgba[4 * i + 1] + 0.0722 * rgba[4 * i + 2]);
}, png.toString("base64"));

for (const colorScheme of ["light", "dark"] as const)
  test(`without colour every ground differs from every other (${colorScheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme });
    await open(page);
    // Only the grounds: without the figure on them, and without a tone, so the strokes have to tell.
    await page.addStyleTag({ content: ".zorec-ground .zorec-figure { visibility: hidden } .zorec-ground { --ground: transparent !important; --ink: currentColor !important }" });
    const pictures: number[][] = [];
    for (const mood of MOODS) pictures.push(await grey(page, await page.locator(`.zorec-ground[data-mood="${mood}"]`).screenshot()));
    const alike: string[] = [];
    for (let a = 0; a < MOODS.length; a++)
      for (let b = a + 1; b < MOODS.length; b++) {
        const pixels = Math.min(pictures[a].length, pictures[b].length);
        let differ = 0;
        for (let i = 0; i < pixels; i++) if (Math.abs(pictures[a][i] - pictures[b][i]) > 24) differ++;
        if (differ / pixels < 0.03) alike.push(`${MOODS[a]} and ${MOODS[b]}: ${((100 * differ) / pixels).toFixed(1)} %`);
      }
    expect(alike).toEqual([]);
  });

test("the page of poses has no accessibility violations", async ({ page }) => {
  await open(page);
  await expect(page.locator(".zorec-figure[data-pose]")).toHaveCount(16 + MOODS.length);
  expect(await violations(page)).toEqual([]);
});

const calm = { incidents: [], unhealthy: [], offline_hosts: [], decisions: [], working: [] };
const cases: [string, string, string, object][] = [
  ["quiet", "calm", "Ask Zorec · calm", {}],
  ["approval", "waits", "Ask Zorec · waits for you · 2 decisions open", { decisions: [1, 2] }],
  ["working", "works", "Ask Zorec · working · Working on 1 job", { working: [{ category: "restart" }] }],
  ["maintenance", "maintenance", "Ask Zorec · maintenance · Maintenance running", { working: [{ category: "patch" }] }],
  ["warning", "problem", "Ask Zorec · flagged · 1 problem open", { incidents: [{ target: "service/a", state: "open" }] }],
  ["critical", "problem", "Ask Zorec · several problems · 2 problems open", { incidents: [{ target: "service/a", state: "open" }, { target: "service/b", state: "open" }] }],
  ["offline", "offline", "Ask Zorec · no connection · Something is offline", { offline_hosts: ["nuc-a"] }],
];
/** The overview of the demo, with a state of the fleet that a test decides. */
async function fleet(page: Page, state: () => object) {
  await page.addInitScript(() => localStorage.setItem("opstend.zorec.seen", new Date().toDateString()));
  await page.route("**/api/overview", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...(await response.json()), ...calm, ...state() } });
  });
}

test("in the app the mood follows from the fleet, and the name of the figure says it", async ({ page }) => {
  let state: object = {};
  await fleet(page, () => state);
  for (const [mood, pose, name, now] of cases) {
    state = now;
    await page.goto("/#/jobs");
    await page.reload();
    const corner = page.locator(".zorec-fab");
    await expect(corner).toHaveAttribute("data-mood", mood);
    await expect(corner.locator(".zorec-figure")).toHaveAttribute("data-pose", pose);
    await expect(corner).toHaveAccessibleName(name);
  }
});

test("healthy again for 15 seconds, dozing after 45 seconds of calm, awake with a movement", async ({ page }) => {
  let state: object = { offline_hosts: ["nuc-a"] };
  await page.clock.install();
  await fleet(page, () => state);
  await page.goto("/#/jobs");
  const corner = page.locator(".zorec-fab");
  await expect(corner).toHaveAttribute("data-mood", "offline");
  state = {};
  await page.clock.runFor(16_000); // the app looks again every 15 seconds
  await expect(corner).toHaveAttribute("data-mood", "recovered");
  await page.clock.runFor(15_500);
  await expect(corner).toHaveAttribute("data-mood", "quiet");
  await page.clock.runFor(46_000);
  await expect(corner).toHaveAttribute("data-mood", "sleepy");
  await expect(corner.locator(".zorec-figure")).toHaveAttribute("data-pose", "dozes");
  await page.mouse.move(200, 300);
  await expect(corner).toHaveAttribute("data-mood", "quiet");
});

test("he waves on the first visit of a day until the person does something, looks up on the map, and looks away from a secret", async ({ page }) => {
  await page.route("**/api/overview", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...(await response.json()), ...calm } });
  });
  await page.goto("/#/jobs");
  const pose = page.locator(".zorec-fab .zorec-figure");
  await expect(pose).toHaveAttribute("data-pose", "waves");
  await page.keyboard.press("Shift");
  await expect(pose).toHaveAttribute("data-pose", "calm");
  await page.reload();
  await expect(pose).toHaveAttribute("data-pose", "calm");
  await page.goto("/#/network/topology");
  await expect(pose).toHaveAttribute("data-pose", "looks-up");
  await page.goto("/#/settings?tab=signin");
  const secret = page.locator('#main input[type="password"]').first();
  await secret.focus();
  await expect(pose).toHaveAttribute("data-pose", "looks-away");
  await secret.blur();
  await expect(pose).toHaveAttribute("data-pose", "calm");
});
