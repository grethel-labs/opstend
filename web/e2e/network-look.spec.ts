import { expect, test, type Page } from "@playwright/test";

// The network in the new look: what needs a person first, the network drawn, the map with its
// nodes as elements and a legend.
// What a test puts in the place of an answer must reach the page.
test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const sideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const map = async (page: Page, path = "/#/network/topology") => {
  await page.goto(path);
  await page.locator(".topo svg").waitFor({ timeout: 20_000 });
  await page.evaluate(() => window.page!.ready());
};
type Entry = { id: string; kind: string; name: string; actions: { name: string; effect: string }[] };
const nodes = (page: Page) => page.evaluate(() => window.page!.index({ under: "network/map" }).filter((e) => e.kind === "node")) as Promise<Entry[]>;

test("what OpsTend found stands first, then the network as a drawing that leads to its parts", async ({ page }) => {
  await page.goto("/#/network");
  const sections = page.locator("main section h2");
  await expect(sections.first()).toHaveText("What OpsTend finds in the network");
  const drawing = page.getByRole("group", { name: /devices, .* clients/i });
  await drawing.getByRole("link", { name: "Devices" }).click();
  await expect(page).toHaveURL(/#\/network\/devices$/);
});

test("a device is opened by its name, on a phone without sideways scrolling", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  for (const path of ["/network", "/network/devices", "/network/clients", "/network/vlans", "/network/path", "/network/sources", "/network/topology"]) {
    await page.goto(`/#${path}`);
    await page.locator("main h1").waitFor();
    await page.evaluate(() => window.page!.ready());
    expect(await sideways(page), path).toBeLessThanOrEqual(0);
    const ids = await page.evaluate(() => window.page!.index().map((e) => e.id));
    expect(new Set(ids).size, path).toBe(ids.length);
  }
  await page.goto("/#/network/devices");
  await page.getByRole("link", { name: /sw-workshop/ }).click();
  await expect(page).toHaveURL(/#\/devices\//);
});

test("blocking a client ends at the preview of its job", async ({ page }) => {
  await page.goto("/#/network/clients");
  await page.getByRole("button", { name: /^Block/ }).first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
});

test("a path check that fails says why", async ({ page }) => {
  await page.route("**/api/network/explain", (route) => route.fulfill({ status: 500, json: { detail: "the gateway did not answer" } }));
  await page.goto("/#/network/path");
  await page.getByLabel(/^From/).selectOption({ label: "phone-tom (Client)" });
  await page.getByLabel(/^To/).selectOption({ label: "media (VM)" });
  await page.getByRole("button", { name: "Check path" }).click();
  await expect(page.getByRole("alert")).toContainText("the gateway did not answer");
});

test("a source that could not be removed says why", async ({ page }) => {
  await page.route("**/api/network/sources/*", (route) =>
    route.request().method() === "DELETE" ? route.fulfill({ status: 409, json: { detail: "the source is in use" } }) : route.fallback());
  await page.route("**/api/network/sources", async (route) => {
    const real = await (await route.fetch()).json() as Record<string, unknown>[];
    await route.fulfill({ json: real.map((s) => ({ ...s, origin: "app" })) });
  });
  await page.goto("/#/network/sources");
  await page.getByRole("button", { name: /^Remove/ }).first().click();
  await expect(page.getByRole("alert")).toContainText("the source is in use");
});

test("every node of the map is an element with its own actions", async ({ page }) => {
  await map(page);
  const found = await nodes(page);
  const drawn = await page.locator(".topo svg [data-excaliplant-hook-id]").evaluateAll((all) => new Set(all.map((n) => n.getAttribute("data-excaliplant-hook-id"))).size);
  expect(found.length).toBeGreaterThan(3);
  expect(found.length).toBeLessThanOrEqual(drawn);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  const sw = found.find((e) => e.name === "sw-workshop")!;
  expect(sw.actions.map((a) => `${a.name}:${a.effect}`)).toEqual(["select:look", "open:look"]);
  await page.evaluate((id) => window.page!.invoke(id, "select"), sw.id);
  await expect(page.getByRole("link", { name: "Open details" })).toBeVisible();
  await page.evaluate((id) => window.page!.invoke(id, "open"), sw.id);
  await expect(page).toHaveURL(/#\/devices\//);
});

test("the map has a legend that says states and lines in words", async ({ page }) => {
  await map(page);
  const legend = page.locator('[data-el="network/legend"]');
  for (const word of ["fine", "notice", "problem", "slow", "VPN", "published", "Wi-Fi"]) await expect(legend).toContainText(word);
  // Each coloured line of the legend has the colour the map draws it with.
  for (const [line, token] of [["slow", "warn"], ["vpn", "info"], ["published", "accent"], ["vlan", "bad"]]) {
    const [drawn, wanted] = await legend.locator(`.map-line.${line}`).evaluate((el, name) => {
      const probe = document.body.appendChild(document.createElement("i"));
      probe.style.color = `var(--look-${name})`;
      const colour = getComputedStyle(probe).color;
      probe.remove();
      return [getComputedStyle(el).borderTopColor, colour];
    }, token);
    expect(drawn, line).toBe(wanted);
  }
});

const KINDS = ["important", "edited", "missing", "problem", "new", "done"] as const;

test("a mark on a node is drawn behind it, and the six kinds differ without colour", async ({ page }) => {
  await map(page);
  const sw = (await nodes(page)).find((e) => e.name === "sw-workshop")!;
  const node = page.locator(`.topo [data-el="${sw.id}"]`);
  const pictures = new Set<string>();
  for (const kind of KINDS) {
    await page.evaluate(([id, k]) => { window.page!.clear("guide"); window.page!.mark(id, k as "new", undefined, "guide"); }, [sw.id, kind]);
    const copy = node.locator(`.map-mark[data-kind="${kind}"]`);
    await expect(copy).toHaveCount(1);
    expect(await node.evaluate((n) => n.firstElementChild?.classList.contains("map-mark"))).toBe(true);
    await page.locator(".topo").evaluate((el) => { el.style.filter = "grayscale(1)"; });
    const box = (await node.boundingBox())!;
    pictures.add((await page.screenshot({ animations: "disabled", clip: { x: box.x - 16, y: box.y - 16, width: box.width + 32, height: box.height + 32 } })).toString("base64"));
  }
  expect(pictures.size).toBe(KINDS.length);
  await page.evaluate(() => window.page!.clear("guide"));
  await expect(node.locator(".map-mark")).toHaveCount(0);
});

/** Text of the drawn map and what lies under its middle, both read from the drawing. */
const contrasts = (page: Page) => page.locator(".topo svg").evaluate((svg) => {
  const rgb = (c: string) => (c.startsWith("#") ? [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)) : (c.match(/[\d.]+/g) ?? []).slice(0, 3).map(Number));
  const light = (c: string) => {
    const [r, g, b] = rgb(c).map((v) => { const x = v / 255; return x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const card = getComputedStyle(document.querySelector(".topo")!).backgroundColor;
  const shapes = [...svg.querySelectorAll<SVGGraphicsElement>("path, rect, ellipse, polygon")]
    .filter((s) => !s.closest("[display=none], [opacity='0'], [opacity=\"0\"], .map-mark"));
  const out: { text: string; ratio: number }[] = [];
  for (const text of svg.querySelectorAll<SVGTextElement>("text")) {
    if (text.closest("[display=none]") || !text.textContent?.trim()) continue;
    const t = text.getBoundingClientRect();
    const x = t.x + t.width / 2, y = t.y + t.height / 2;
    let ground = card;
    // The last filled shape drawn before the text that holds its middle.
    for (const s of shapes) {
      if (!(s.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
      const fill = s.getAttribute("fill");
      const b = s.getBoundingClientRect();
      if (fill && fill !== "none" && fill !== "transparent" && x >= b.left && x <= b.right && y >= b.top && y <= b.bottom) ground = fill;
    }
    const [hi, lo] = [light(getComputedStyle(text).fill), light(ground)].sort((a, b) => b - a);
    out.push({ text: text.textContent, ratio: (hi + 0.05) / (lo + 0.05) });
  }
  return out;
});

for (const scheme of ["light", "dark"] as const) {
  test(`all text in the drawn map is readable in ${scheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await map(page, "/#/network/topology?layers=physical,network,access");
    const all = await contrasts(page);
    expect(all.length).toBeGreaterThan(10);
    expect(all.filter((c) => c.ratio < 4.5)).toEqual([]);
    // The same for a node that is chosen or under the pointer: it is filled anew then.
    const sw = (await nodes(page)).find((e) => e.name === "sw-workshop")!;
    await page.evaluate((id) => window.page!.invoke(id, "select"), sw.id);
    await expect(page.getByRole("link", { name: "Open details" })).toBeVisible();
    expect((await contrasts(page)).filter((c) => c.ratio < 4.5)).toEqual([]);
    // It is filled and outlined with tokens of the look, not with colours of the drawing library.
    const shape = page.locator(`.topo [data-el="${sw.id}"] [data-excaliplant-variant="click"] [fill]:not([fill="none"]):not(text)`).first();
    const [drawn, wanted] = await shape.evaluate((el) => {
      const probe = document.body.appendChild(document.createElement("i"));
      probe.style.color = "var(--look-soft)";
      const colour = getComputedStyle(probe).color;
      probe.remove();
      return [getComputedStyle(el).fill, colour];
    });
    expect(drawn).toBe(wanted);
  });
}

test("on a phone held across, the zoom buttons stand on the left, clear of Zorec", async ({ page }) => {
  await page.setViewportSize({ width: 740, height: 360 });
  await map(page);
  const canvas = (await page.locator(".topo .canvas").boundingBox())!;
  expect(canvas.height).toBeLessThan(420);
  const fab = (await page.locator(".zorec-fab").boundingBox())!;
  for (const button of await page.locator(".topo .zoom button").all()) {
    await button.scrollIntoViewIfNeeded();
    const b = (await button.boundingBox())!;
    expect(b.x - canvas.x).toBeLessThan(canvas.width / 2);
    expect(b.x + b.width <= fab.x || b.x >= fab.x + fab.width || b.y + b.height <= fab.y || b.y >= fab.y + fab.height).toBe(true);
  }
});

test("after the map was drawn again, its nodes still act on what is shown now", async ({ page }) => {
  await map(page);
  await page.getByRole("checkbox", { name: "Networks, VMs and containers" }).check();
  await expect(page.locator(".topo .zoomed svg")).toContainText("media");
  await page.evaluate(() => window.page!.ready());
  const sw = (await nodes(page)).find((e) => e.name === "sw-workshop")!;
  await page.evaluate((id) => window.page!.invoke(id, "select"), sw.id);
  await expect(page.getByRole("link", { name: "Open details" })).toBeVisible();
});

// The panel follows the drawing (#804): a flat one leaves no empty bands, and one too large to
// be read as a whole opens enlarged, with the gateway in sight.
test("the panel of the map takes the drawing's height, and a large map opens readable", async ({ page }) => {
  await map(page, "/#/network/topology?layers=access");
  const seen = () => page.locator(".topo .canvas").evaluate((canvas) => {
    const drawing = canvas.querySelector("svg")!;
    const inner = canvas.querySelector<HTMLElement>(".zoomed")!;
    const zoom = new DOMMatrix(getComputedStyle(inner).transform).a;
    const all = drawing.viewBox.baseVal;
    return { width: canvas.clientWidth, height: canvas.clientHeight, zoom, text: 16 * zoom * Math.min(inner.offsetWidth / all.width, inner.offsetHeight / all.height) };
  });
  const flat = await seen();
  expect(flat.height).toBeLessThan((flat.width * 9) / 16);
  expect(flat.height).toBeGreaterThanOrEqual(320);
  expect(flat.text).toBeGreaterThan(8.9);
  expect(flat.zoom).toBeGreaterThan(1);
  await page.getByRole("button", { name: "Show all" }).click();
  expect((await seen()).zoom).toBe(1);
  await page.getByRole("button", { name: "100 %" }).click();
  expect((await seen()).text).toBeCloseTo(16, 0);
});

test("the legend says everything in one size", async ({ page }) => {
  await page.goto("/#/network/topology?layers=physical,network");
  const legend = page.locator('[data-el="network/legend"]');
  await expect(legend).toContainText("Independent application");
  const sizes = await legend.locator(".map-legend > span, .legend > span").evaluateAll((all) => [...new Set(all.map((s) => getComputedStyle(s).fontSize))]);
  expect(sizes).toHaveLength(1);
});

test("Zorec may check a path, which only reads", async ({ page }) => {
  await page.goto("/#/network/path");
  await page.getByLabel(/^From/).selectOption({ label: "phone-tom (Client)" });
  await page.getByLabel(/^To/).selectOption({ label: "media (VM)" });
  await page.evaluate(() => window.page!.ready());
  expect(await page.evaluate(() => window.page!.invoke("network/path/check", "press"))).toMatchObject({ ok: true });
  await expect(page.locator(".steps li").first()).toBeVisible();
});
