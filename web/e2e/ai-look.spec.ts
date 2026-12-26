import { expect, test, type Page } from "@playwright/test";

// Inference and writing an adapter in the new look: who answers whom and the way of a change are
// drawn, every part is an element, and what only a person may do says so.
// What a test puts in the place of an answer must reach the page.
test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const engine = (id: string, name: string, model: string, host: string, connected: boolean) => ({
  id, name, adapter: "inference-engine", state: "running", host, host_name: host, gpu: false, gpu_name: "", gpu_memory: null,
  memory_mb: 4096, model, model_name: model, context: 32768, checks: { ok: 3, all: 3 }, speed: null, connected,
});
const SERVICE = {
  application: { id: "engine-a", name: "Engine A", adapter: "inference-engine", state: "running", model: null, host: "h", host_name: "host-b" },
  managed: null, connected: true, active: true, enabled: true, starting: null, not_installable: "", hosts: [], release: "1.0",
  engines: [engine("engine-a", "Engine A", "Qwen Large", "host-b", true), engine("engine-b", "Engine B", "Qwen Small", "nuc-a", false)],
  gateway: { id: "gateway", name: "AI gateway", state: "running", host: "h", host_name: "host-b", checks: { ok: 2, all: 2 }, engines: ["Engine A"] },
};
const TABLE = {
  models: [{ id: "qwen-large", name: "Qwen Large", repository: "acme/x", file: "x.gguf", quantization: "Q4_K_M", size: 2e9, draft: false, origin: null, profiles: null }],
  battery: null,
  engines: [{
    id: "engine-a", name: "Engine A", active: { id: "qwen-large", profile: "fast" }, models: {},
    discovery: {
      approved: ["acme/finetune"], scanner_ready: true, verification: null,
      candidates: [{
        repository: "acme/finetune", revision: "b".repeat(40), publisher: "acme", license: "apache-2.0", checked_at: null,
        state: "fresh", error: null, admission: "pending", admission_reason: null,
        artifacts: [{ file: "f.gguf", size_bytes: 2e9, sha256: "1".repeat(64), pin_state: "pinned", malware_scan: {} }],
      }],
    },
  }],
};

type Entry = { id: string; name: string; actions: { name: string; effect: string }[] };
const index = async (page: Page) => {
  await page.evaluate(() => window.page!.ready());
  return page.evaluate(() => window.page!.index()) as Promise<Entry[]>;
};

const open = async (page: Page) => {
  await page.route("**/api/model-service", (route) => route.fulfill({ json: SERVICE }));
  await page.route("**/api/model-table", (route) => route.fulfill({ json: TABLE }));
  await page.goto("/#/settings?tab=inference");
  await page.getByTestId("model-candidate").waitFor();
};

test("who answers whom is drawn from Zorec over the gateway to the engines", async ({ page }) => {
  await open(page);
  const way = page.getByRole("group", { name: /^Way of a question/ });
  await expect(way).toHaveAccessibleName("Way of a question: Zorec → AI gateway → Engine A, Engine B");
  for (const part of ["Qwen Large", "nuc-a", "not connected to the gateway yet"]) await expect(way).toContainText(part);
  await expect(page.getByRole("img", { name: /^Replacing downloads and checks/ })).toContainText("Standard battery");
});

test("states stand at the right edge of their card, and the reference beside the heading", async ({ page }) => {
  await open(page);
  for (const card of await page.locator(".ai-card").all()) {
    const state = card.locator(".row.between .pill");
    const [outer, inner] = [await card.boundingBox(), await state.boundingBox()];
    expect(Math.abs(outer!.x + outer!.width - (inner!.x + inner!.width))).toBeLessThan(2);
  }
  await page.goto("/#/apps/write");
  const [words, link] = [await page.locator(".ai-head").boundingBox(), await page.getByRole("link", { name: "Every field explained" }).boundingBox()];
  expect(link!.x).toBeGreaterThan(words!.x + words!.width);
});

test("Inference has one id for each part, and asking an engine waits for a person", async ({ page }) => {
  let asked: unknown = null;
  await page.route("**/api/model-table/refresh", (route) => { asked = route.request().postDataJSON(); return route.fulfill({ status: 202, json: {} }); });
  await open(page);
  const found = await index(page);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  const waits = await page.evaluate(() => window.page!.invoke("models/discovered/engine-a/refresh", "press"));
  expect(waits).toMatchObject({ ok: true, waits: "confirmation" });
  expect(asked).toBeNull();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  expect(asked).toBeNull();
  await page.getByRole("button", { name: "Read the repositories again" }).click();
  await expect.poll(() => asked).toEqual({ engine: "engine-a" });
});

test("on a phone Inference does not scroll sideways", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await open(page);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
});

test("writing an adapter shows where it stands, and only a person saves it", async ({ page }) => {
  await page.route("**/api/catalog/import", (route) => route.fulfill({ json: { saved: "my-notes", problems: [] } }));
  await page.goto("/#/apps/write");
  const way = page.getByRole("img", { name: /^The way of an adapter/ });
  await expect(way.locator(".drawn-box", { hasText: "Write" })).toContainText("You are here");
  await expect(page.getByRole("textbox", { name: "Adapter (YAML)" })).toHaveValue(/^id: /m);
  await index(page);
  const refused = await page.evaluate(() => window.page!.invoke("write-adapter/form/save", "press"));
  expect(refused.ok).toBe(false);
  await page.getByRole("button", { name: "Check and save" }).click();
  await expect(way.locator(".drawn-box", { hasText: "Sandbox" })).toContainText("You are here");
  await expect(page.getByRole("link", { name: "Try it in a sandbox" })).toHaveAttribute("href", "#/apps/install/my-notes");
});
