import { expect, test, type Page } from "@playwright/test";
import { approveChange } from "./pages";

// Systems in the new look: a machine is a box with what runs on it.
// What a test puts in the place of an answer must reach the page.
test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const hostRow = (page: Page, name: string) => page.locator(".host-row", { has: page.getByRole("link", { name, exact: true }) });
const sideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test("each host is a box with its guests, and the ones with a problem stand first", async ({ page }) => {
  await page.goto("/#/infra");
  const box = hostRow(page, "nuc-a").locator(".hostbox");
  await expect(box).toContainText("Proxmox VE");
  await expect(box.locator(".hostbox-inside .drawn-box").first()).toBeVisible();
  await expect(hostRow(page, "nuc-a").getByRole("meter", { name: "CPU nuc-a" })).toBeVisible();
  const nuc = ((await (await page.request.get("/api/hosts")).json()) as { name: string; running: number; guests: number }[]).find((h) => h.name === "nuc-a")!;
  await expect(hostRow(page, "nuc-a").locator('[data-el$="/running"]')).toContainText(`${nuc.running} / ${nuc.guests}`);

  const hosts = await (await page.request.get("/api/hosts")).json() as { name: string; health: string; stale?: boolean }[];
  const rank = (h: { health: string; stale?: boolean }) => (h.health === "critical" ? 0 : h.health === "warning" ? 1 : h.stale || h.health === "unknown" ? 2 : h.health === "maintenance" ? 3 : 4);
  const expected = [...hosts].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name)).map((h) => h.name);
  await expect(page.locator(".host-row .hostbox-head .text-link")).toHaveText(expected);
});

test("guests that do not fit in a box stay reachable without a mouse", async ({ page }) => {
  await page.route("**/api/guests", async (route) => {
    const real = await (await route.fetch()).json() as Record<string, unknown>[];
    const host = real[0].host_id;
    const many = Array.from({ length: 12 }, (_, i) => ({ ...real[0], id: `many:${i}`, host_id: host, name: `many-${i}`, template: false }));
    await route.fulfill({ json: many });
  });
  await page.goto("/#/infra");
  const more = page.getByRole("link", { name: "6 more VMs and containers" });
  await more.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#\/hosts\//);
});

test("a guest row opens its guest, on a phone as a card", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto("/#/infra?tab=guests");
  await expect(page.locator("tbody td", { hasText: /^photos/ })).toBeVisible();
  expect(await sideways(page)).toBeLessThanOrEqual(0);
  await page.locator("tbody td", { hasText: /^photos/ }).getByRole("link").click();
  await expect(page.getByRole("heading", { name: "photos" })).toBeVisible();
});

test("the rest of a host's guests leads to the table of this host", async ({ page }) => {
  await page.route("**/api/hosts/linux%3Anuc-c", async (route) => {
    const real = await (await route.fetch()).json() as { guests: Record<string, unknown>[] };
    const guests = Array.from({ length: 30 }, (_, i) => ({ ...real.guests[0], id: `many:${i}`, name: `many-${i}`, template: false }));
    await route.fulfill({ json: { ...real, guests } });
  });
  // The table stands below the memory of the machine, which is still being read.
  let read = () => {};
  const late = new Promise<void>((done) => { read = done; });
  await page.route("**/api/hosts/linux%3Anuc-c/memory", async (route) => { await late; await route.continue(); });
  await page.goto("/#/hosts/linux%3Anuc-c");
  const more = page.getByRole("link", { name: "7 more VMs and containers" });
  for (let time = 0; time < 2; time++) {
    await more.focus();
    await page.keyboard.press("Enter");
    if (time === 0) {
      await expect(page.locator('[data-el="host/guests"]')).toBeHidden();
      read();
    }
    await expect(page.locator('[data-el="host/guests"]')).toBeFocused();
    await expect(page).toHaveURL(/#\/hosts\/linux%3Anuc-c$/);
  }
});

const HOST = "/#/hosts/linux%3Anuc-c";
const WAITS = "Not changed yet: the job waits under Jobs.";
const mode = async (page: Page) => (await (await page.request.get("/api/hosts/linux%3Anuc-c")).json()).update_mode.chosen as string;
/** Chooses an update rule and saves it: what follows is the preview of its job. */
async function saveMode(page: Page, value: string) {
  await page.locator('select[name="update-mode"]').selectOption(value);
  await page.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Save" }).click();
}
/** An update rule the host does not have, whatever an earlier test left: only that is a change. */
async function otherMode(page: Page) {
  const select = page.locator('select[name="update-mode"]');
  await expect(select).toBeVisible();
  return (await select.inputValue()) === "manual" ? "all" : "manual";
}
/** Sets the rule back over the API, so that a test that failed half way leaves the demo as it
 * found it. `jobs` are the ones it made: one still waiting would lock the host. */
async function restore(page: Page, value: string, jobs: string[]) {
  const { csrf } = await (await page.request.get("/api/session")).json();
  const headers = { "x-csrf-token": csrf };
  for (const id of jobs) {
    const { job } = await (await page.request.get(`/api/jobs/${id}`)).json();
    if (job.state === "awaiting_approval") await reject(page, `/api/jobs/${id}`);
  }
  if ((await mode(page)) === value) return;
  const made = await page.request.post("/api/settings/changes", { headers, data: { changes: { "hosts/linux:nuc-c/updates": value } } });
  const job = await made.json();
  expect((await page.request.post(`/api/jobs/${job.id}/approve`, { headers, data: { fingerprint: job.fingerprint } })).ok()).toBe(true);
  await expect.poll(() => mode(page)).toBe(value);
}
/** A job left waiting would lock the host for the tests that follow. */
async function reject(page: Page, job: string) {
  const { csrf } = await (await page.request.get("/api/session")).json();
  expect((await page.request.post(`${job}/reject`, { headers: { "x-csrf-token": csrf }, data: { reason: "" } })).ok()).toBe(true);
}

test("the update rule of a host is a draft, then a job that holds nothing before it is approved", async ({ page }) => {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET") sent.push(new URL(r.url()).pathname); });
  await page.goto(HOST);
  await page.locator('select[name="update-mode"]').selectOption(await otherMode(page));
  const band = page.getByRole("region", { name: "Unsaved changes" });
  await expect(band).toBeVisible();
  expect(sent).toEqual([]);
  const before = await mode(page);
  const answer = page.waitForResponse((r) => r.url().endsWith("/api/settings/changes") && r.ok());
  await band.getByRole("button", { name: "Save" }).click();
  const job = `/api/jobs/${(await (await answer).json()).id}`;
  try {
    await expect(page.getByRole("dialog")).toContainText("→");
    await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByRole("alert")).toContainText(WAITS);
    await expect(band).toContainText("1 change, not saved");
    expect(await mode(page)).toBe(before);
  } finally {
    await reject(page, job);
  }
});

test("an approved update rule holds and the band goes", async ({ page }) => {
  const jobs: string[] = [];
  page.on("response", async (r) => { if (r.url().endsWith("/api/settings/changes") && r.ok()) jobs.push((await r.json()).id); });
  await page.goto(HOST);
  const select = page.locator('select[name="update-mode"]');
  const other = await otherMode(page);
  const before = await select.inputValue();
  try {
    await saveMode(page, other);
    await approveChange(page);
    await expect.poll(() => mode(page)).toBe(other);
    await expect(page.getByRole("region", { name: "Unsaved changes" })).toHaveCount(0);
    // back to what was, so that the demo is as before for who comes next
    await saveMode(page, before);
    await approveChange(page);
    await expect.poll(() => mode(page)).toBe(before);
  } finally {
    await restore(page, before, jobs);
  }
});

test("a choice made before the page has the approved rule is not thrown away", async ({ page }) => {
  // The host's answers are held back from the approval on, as on a slow link.
  let hold = false;
  let release = () => {};
  const released = new Promise<void>((done) => { release = done; });
  await page.route("**/api/hosts/linux%3Anuc-c", async (route) => {
    const response = await route.fetch();
    if (hold) await released;
    await route.fulfill({ response });
  });
  const jobs: string[] = [];
  page.on("response", async (r) => { if (r.url().endsWith("/api/settings/changes") && r.ok()) jobs.push((await r.json()).id); });
  await page.goto(HOST);
  const select = page.locator('select[name="update-mode"]');
  const other = await otherMode(page);
  const before = await select.inputValue();
  try {
    await saveMode(page, other);
    hold = true;
    await approveChange(page);
    await select.selectOption(before);
    const answered = page.waitForResponse((r) => r.url().endsWith("/api/hosts/linux%3Anuc-c"));
    release();
    await answered;
    // The new rule is in: the old one, chosen again meanwhile, is now a change to save.
    await expect(page.getByRole("region", { name: "Unsaved changes" })).toContainText("1 change, not saved");
    await expect(select).toHaveValue(before);
  } finally {
    release();
    await restore(page, before, jobs);
  }
});

// No machine of the demo can be a router, so the job that answers is the test's own here;
// tests/test_settings_index.py holds that the server makes one job of the two.
test("update rule and router together are one job with one preview", async ({ page }) => {
  const sent: unknown[] = [];
  const step = (effect: string) => ({ title: effect, effect, action: "settings.change", state: "pending" });
  await page.route("**/api/settings/changes", (route) => {
    sent.push(route.request().postDataJSON());
    return route.fulfill({ json: { id: "both", title: "Change 2 settings", state: "awaiting_approval", fingerprint: "f", target: "host/linux:nuc-c", category: "deploy", requested_by: "demo", reason: "", warnings: [], steps: [step("rule: automatic → manual"), step("router: no → yes")] } });
  });
  await page.route("**/api/settings/index", async (route) => {
    const real = await (await route.fetch()).json() as object[];
    await route.fulfill({ json: [...real, { id: "hosts/linux:nuc-c/router" }] });
  });
  await page.goto(HOST);
  await page.getByRole("checkbox", { name: "This machine routes between networks" }).click();
  const chosen = await otherMode(page);
  await saveMode(page, chosen);
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("automatic → manual");
  await expect(dialog).toContainText("no → yes");
  expect(sent).toEqual([{ changes: { "hosts/linux:nuc-c/updates": chosen, "hosts/linux:nuc-c/router": true } }]);
});

test("a save the server refuses is reported as not done, with its reason", async ({ page }) => {
  await page.route("**/api/settings/changes", (route) => route.fulfill({ status: 409, json: { detail: "Nothing would change." } }));
  await page.goto(HOST);
  await page.locator('select[name="update-mode"]').selectOption(await otherMode(page));
  await expect(page.getByRole("region", { name: "Unsaved changes" })).toBeVisible();
  const result = await page.evaluate(() => (window as unknown as { page: { invoke: (id: string, action: string) => Promise<unknown> } }).page.invoke("host/rules/band/save", "press"));
  expect(result).toEqual({ ok: false, reason: "Nothing would change." });
});

test("what waits or is wrong on a host stands before its load", async ({ page }) => {
  await page.goto("/#/hosts/linux%3Anuc-c");
  await expect(page.locator(".hostbox")).toBeVisible();
  const order = await page.evaluate(() => [...document.querySelectorAll("main [data-el]")].map((n) => (n as HTMLElement).dataset.el!));
  const at = (id: string) => order.indexOf(id);
  expect(order.findIndex((id) => id.startsWith("host/box/"))).toBeGreaterThan(-1);
  expect(at("host/load")).toBeGreaterThan(order.findIndex((id) => id.startsWith("host/box/")));
  if (at("host/attention") > -1) expect(at("host/attention")).toBeLessThan(at("host/load"));
});

test("many waiting updates do not push the machine off the screen, security ones stand first", async ({ page }) => {
  await page.route("**/api/hosts/linux%3Anuc-c", async (route) => {
    const real = await (await route.fetch()).json() as Record<string, unknown>;
    const updates = Array.from({ length: 40 }, (_, i) => ({ id: `u${i}`, notes: `update-${i}`, current: "1", available: "2", security: i === 39 }));
    await route.fulfill({ json: { ...real, updates } });
  });
  await page.goto("/#/hosts/linux%3Anuc-c");
  const waiting = page.locator('[data-el="host/attention"]');
  await expect(waiting.locator('[data-el^="host/attention/updates/"]')).toHaveCount(3);
  await expect(waiting.locator('[data-el^="host/attention/updates/"]').first()).toContainText("update-39");
  await page.getByRole("button", { name: "Show all 40 updates" }).click();
  await expect(waiting.locator('[data-el^="host/attention/updates/"]')).toHaveCount(40);
});

for (const path of ["/infra", "/infra?tab=guests", "/hosts/linux:nuc-a", "/guests/pve:home:101", "/devices/unifi:sw"]) {
  test(`${path} fits a phone and its ids are unique`, async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 700 });
    await page.goto(`/#${path}`);
    await page.locator("main h1").first().waitFor();
    await expect(page.locator("main").getByTestId("loading")).toHaveCount(0);
    expect(await sideways(page)).toBeLessThanOrEqual(0);
    const ids = await page.evaluate(() => [...document.querySelectorAll("main [data-el]")].map((n) => (n as HTMLElement).dataset.el!));
    expect(ids.filter((id, i) => ids.indexOf(id) !== i)).toEqual([]);
  });
}
