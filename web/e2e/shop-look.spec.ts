import { expect, test, type Page } from "@playwright/test";
import { settled } from "./pages";
import { overview } from "./shop-fixtures";

// The shop as elements: what waits for a person stands on top, a tile shows the way of a job
// that is under way, its rarer actions sit in one menu, and nothing Zorec does changes anything.

test.use({ serviceWorkers: "block" });

const index = (page: Page) => page.evaluate(async () => { await window.page!.ready(); return window.page!.index(); });
const invoke = (page: Page, id: string, action = "press") =>
  page.evaluate(async ([at, what]) => { await window.page!.ready(); return window.page!.invoke(at, what); }, [id, action]);

/** Jellyfin's job waits for approval, Speech has a version that waits, the sandbox is running. */
function waitingOverview() {
  const o = structuredClone(overview);
  const jelly = o.programs.find((p) => p.id === "jellyfin")!.instances[0];
  jelly.job = { id: "j-approve", state: "awaiting_approval", title: "Update Jellyfin" };
  jelly.update = null;
  o.programs.find((p) => p.id === "kuma")!.waiting = { version: "2.1.0", status: "waits", reasons: [] };
  return o;
}

test.beforeEach(async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: waitingOverview() }));
});

test("what waits for a person stands above everything else and has a filter with a count", async ({ page }) => {
  await settled(page, "/apps");
  const waits = page.getByTestId("shop-waiting");
  await expect(waits).toContainText("Jellyfin");
  await expect(waits).toContainText("Uptime Kuma");
  await expect(waits.getByRole("link", { name: "Open the job" })).toHaveAttribute("href", "#/jobs/j-approve");
  const top = (await waits.boundingBox())!.y;
  for (const id of ["shop-flow", "section-installed", "section-available"])
    expect((await page.getByTestId(id).boundingBox())!.y, id).toBeGreaterThan(top);
  await page.getByRole("button", { name: /^Waits for you 2$/ }).click();
  await expect(page.getByTestId("program-tile")).toHaveCount(2);
  await expect(page.locator('[data-testid="program-tile"][data-program="jellyfin"]')).toBeVisible();
  await expect(page.locator('[data-testid="program-tile"][data-program="vaultwarden"]')).toHaveCount(0);
});

test("a filter for what waits can be linked, and nothing leaves 'Not installed' for it", async ({ page }) => {
  await page.goto("/#/apps?filter=waiting");
  await expect(page.getByTestId("program-tile")).toHaveCount(2);
  await page.getByRole("button", { name: /^Not installed/ }).click();
  await expect(page.getByTestId("program-tile")).toHaveCount(3);
});

test("a drawing says where applications come from and where they run", async ({ page }) => {
  await page.route("**/api/apps/update-default", (route) => route.fulfill({ json: { policy: "autonomous", options: { majors: false, wider_rights: false } } }));
  await settled(page, "/apps");
  const flow = page.getByTestId("shop-flow");
  await expect(flow.getByRole("link", { name: "3 sources" })).toHaveAttribute("href", "#/apps/sources");
  await expect(flow).toContainText("9 programs");
  await expect(flow).toContainText("Fully automatic with Zorec");
});

test("a job under way shows its way on the tile of the list", async ({ page }) => {
  const o = waitingOverview();
  const who = o.programs.find((p) => p.id === "whoami")!.instances[0];
  who.state = "draft";
  who.checks_passed = false;
  who.job = { id: "j-run", state: "running", title: "Install" };
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: o }));
  await settled(page, "/apps");
  const way = (id: string) => page.locator(`[data-testid="program-tile"][data-program="${id}"]`).locator(".stations, .beat");
  await expect(way("whoami")).toHaveAttribute("aria-label", /Way of the job/);
  await expect(way("vaultwarden")).toHaveAttribute("aria-label", /way of the update/i);
  await expect(way("postgres")).toHaveCount(0);
});

test("the rarer actions of an application are behind More, and removing only asks for the preview", async ({ page }) => {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET" && !r.url().includes("/api/zorec")) sent.push(`${r.method()} ${new URL(r.url()).pathname} ${r.postData() ?? ""}`); });
  await page.route("**/api/workloads/jelly/actions", (route) => route.fulfill({ json: {
    id: "j9", title: "Remove Jellyfin", steps: [{ action: "workload.remove", params: {}, title: "Remove", effect: "Removed", state: "pending", output: {} }],
    fingerprint: "f", reason: "", state: "awaiting_approval",
  } }));
  await settled(page, "/apps");
  const tile = page.locator('[data-testid="program-tile"][data-program="jellyfin"]');
  await expect(tile.getByRole("button", { name: "Remove" })).toBeHidden();
  await tile.getByText("More", { exact: true }).click();
  await expect(tile.getByRole("button", { name: "Move to another host" })).toBeVisible();
  await tile.getByRole("button", { name: "Remove" }).click();
  await expect(page.getByRole("dialog")).toContainText("Remove Jellyfin");
  expect(sent).toEqual(['POST /api/workloads/jelly/actions {"action":"remove","purge":false}']);
});

test("every control has a name and one id, and Zorec changes nothing by pressing", async ({ page }) => {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET" && !r.url().includes("/api/zorec")) sent.push(r.url()); });
  await settled(page, "/apps");
  const entries = await index(page);
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
  expect(entries.filter((e) => !e.name)).toEqual([]);
  expect(entries.map((e) => e.id)).toContain("shop/jellyfin");
  expect(await invoke(page, "shop-status/look")).toEqual({ ok: true, waits: "confirmation", later: expect.anything() });
  expect(sent).toEqual([]);
});

test("discarding a planned instance asks first, and only a person confirms", async ({ page }) => {
  const o = waitingOverview();
  const who = o.programs.find((p) => p.id === "whoami")!.instances[0];
  who.state = "draft";
  who.checks_passed = false;
  who.job = { id: "j-x", state: "failed", title: "Install" };
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: o }));
  const sent: string[] = [];
  await page.route("**/api/workloads/who/discard", (route) => { sent.push("discard"); return route.fulfill({ json: {} }); });
  await settled(page, "/apps");
  expect(await invoke(page, "shop/whoami/discard")).toEqual({ ok: true, waits: "confirmation" });
  expect(sent).toEqual([]);
  expect(await invoke(page, "shop-confirm/yes")).toMatchObject({ ok: false });
  await page.getByRole("dialog").getByRole("button", { name: "Discard" }).click();
  await expect.poll(() => sent).toEqual(["discard"]);
});

test("the fleet's rule is put forward in the band at the bottom", async ({ page }) => {
  const saved: unknown[] = [];
  await page.route("**/api/apps/update-default", (route) => {
    if (route.request().method() === "PUT") { saved.push(route.request().postDataJSON()); return route.fulfill({ json: {} }); }
    return route.fulfill({ json: { policy: "automatic", options: { majors: false, wider_rights: false } } });
  });
  await settled(page, "/apps");
  await page.getByTestId("update-default").getByRole("combobox").selectOption("autonomous");
  expect(saved).toEqual([]);
  await expect(page.locator(".saveband")).toContainText("Fully automatic with Zorec");
  await page.locator(".saveband").getByRole("button", { name: "Save" }).click();
  await expect.poll(() => saved).toEqual([{ policy: "autonomous", options: { majors: false, wider_rights: false } }]);
});

test("300 programs: the list is there quickly and nothing outside the screen is drawn", async ({ page }) => {
  const many = { ...overview, programs: Array.from({ length: 300 }, (_, i) => ({ ...overview.programs[7], id: `p${i}`, name: `Program ${i}` })) };
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: many }));
  await page.goto("/#/apps");
  await expect(page.getByTestId("program-tile")).toHaveCount(300, { timeout: 15_000 });
  await page.evaluate(() => window.page!.ready());
  const drawn = await page.locator('[data-testid="program-tile"][data-drawn]').count();
  expect(drawn).toBeGreaterThan(0);
  expect(drawn).toBeLessThan(80);
});

// One test a page: each control that only looks or drafts is pressed on a freshly opened page.
for (const path of ["/apps", "/apps/program/speech", "/apps/system", "/apps/sources"]) {
  test(`${path} names every control once, and looking or typing changes nothing`, async ({ page }) => {
    const sent: string[] = [];
    page.on("request", (r) => { if (r.method() !== "GET" && !r.url().includes("/api/zorec")) sent.push(`${r.method()} ${r.url()}`); });
    await settled(page, path);
    const entries = await index(page);
    expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
    expect(entries.filter((e) => !e.name)).toEqual([]);
    const quiet = entries.flatMap((e) => e.actions.filter((a) => a.effect !== "change" && a.name !== "open").map((a) => [e.id, a.name]));
    for (const [id, action] of quiet) {
      await settled(page, path);
      await invoke(page, id, action);
    }
    expect(sent).toEqual([]);
  });
}

/** Six things wait for a person, as on the demo. */
function sixWaiting() {
  const o = waitingOverview();
  for (const [n, id] of ["vaultwarden", "paperless", "inference", "postgres"].entries()) {
    const i = o.programs.find((p) => p.id === id)!.instances[0];
    i.job = { id: `j-${n}`, state: "awaiting_approval", title: "Update" };
    i.update = null;
  }
  return o;
}

test("on a phone the applications start early; the rest of the note and the drawing are one tap away", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: sixWaiting() }));
  await settled(page, "/apps");
  expect((await page.getByTestId("section-installed").boundingBox())!.y).toBeLessThan(1055);
  const rows = page.getByTestId("shop-waiting").getByRole("listitem");
  await expect(rows.filter({ visible: true })).toHaveCount(3);
  await page.getByRole("button", { name: "Show all 6" }).click();
  await expect(rows.filter({ visible: true })).toHaveCount(6);
  const look = page.getByRole("button", { name: "Look now" });
  await expect(look).toBeHidden();
  await page.getByTestId("shop-flow").locator("summary").click();
  await expect(look).toBeVisible();
  const categories = page.getByRole("combobox", { name: "Categories" });
  await categories.selectOption("Media");
  await expect(page.getByTestId("program-tile")).toHaveCount(1);
});

test("on a wide screen the whole note and the drawing are open", async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: sixWaiting() }));
  await settled(page, "/apps");
  await expect(page.getByTestId("shop-waiting").getByRole("listitem").filter({ visible: true })).toHaveCount(6);
  await expect(page.getByRole("button", { name: "Show all 6" })).toBeHidden();
  await expect(page.getByRole("button", { name: "Look now" })).toBeVisible();
  await expect(page.getByTestId("shop-flow").locator("summary")).toBeHidden();
});

test("an instance's state has one colour everywhere and stands at one place on every tile", async ({ page }) => {
  const o = structuredClone(overview);
  o.programs.find((p) => p.id === "jellyfin")!.instances[0].state = "failed";
  o.programs.find((p) => p.id === "vaultwarden")!.instances[0].state = "stopped";
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: o }));
  await page.route("**/api/apps/programs/jellyfin", (route) => route.fulfill({ json: o.programs.find((p) => p.id === "jellyfin") }));
  await settled(page, "/apps");
  const state = (id: string) => page.locator(`[data-testid="program-tile"][data-program="${id}"] .tile-body > :first-child .pill`);
  await expect(state("jellyfin")).toHaveClass(/\bbad\b/);
  await expect(state("vaultwarden")).toHaveClass(/\bplain\b/);
  await expect(state("postgres")).toHaveClass(/\bok\b/);
  await settled(page, "/apps/program/jellyfin");
  await expect(page.getByTestId("instance-row").locator(".pill")).toHaveClass(/\bbad\b/);
  await expect(page.locator('.flow [data-tone="bad"], .flow .pill.bad')).toHaveCount(1);
});

test("Look now runs at once for a person, and Zorec's look waits for one", async ({ page }) => {
  const sent: string[] = [];
  await page.route("**/api/catalog/published/look", (route) => { sent.push("look"); return route.fulfill({ json: { looking: true } }); });
  for (const [path, id] of [["/apps", "shop-status/look"], ["/apps/sources", "look/now"]]) {
    sent.length = 0;
    await settled(page, path);
    expect(await invoke(page, id)).toEqual({ ok: true, waits: "confirmation", later: expect.anything() });
    expect(sent).toEqual([]);
    await page.getByRole("dialog").getByRole("button", { name: "Yes, do it" }).click();
    await expect.poll(() => sent).toEqual(["look"]);
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await page.getByRole("button", { name: "Look now" }).click();
    await expect.poll(() => sent).toEqual(["look", "look"]);
    await expect(page.getByRole("dialog")).toHaveCount(0);
  }
});

test("two probes of the same kind and target keep their own ids", async ({ page }) => {
  const probe = { kind: "http", target: "/health", ok_running: true, ok_copy: true, detail: "200" };
  await page.route("**/api/workloads/ai/reviews/ai%3A1.7.0", (route) => route.fulfill({ json: {
    id: "ai:1.7.0", workload: "ai", kind: "minor", from_version: "1.6.0", to_version: "1.7.0", images: {}, state: "passed", step: 6, model: "qwen4", steps: [],
    probes: [probe, { ...probe, detail: "204" }], adapter: null, reasons: [], job: null, scheduled_for: null, created_at: "", updated_at: "",
  } }));
  await settled(page, "/apps/ai/updates/ai%3A1.7.0");
  await expect(page.getByTestId("review-probe")).toHaveCount(2);
  await index(page);
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
});

test("on a phone every proposal to move is shown, with its words above its buttons", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const offers = [1, 2, 3, 4].map((n) => ({ workload: `app${n}`, name: `Application ${n}`, text: "It runs on a Proxmox server and can get a container of its own.", stateless: true }));
  await page.route("**/api/relocation", (route) => route.fulfill({ json: { offers } }));
  await settled(page, "/apps");
  const rows = page.getByTestId("relocation-offers").getByRole("listitem");
  await expect(rows.filter({ visible: true })).toHaveCount(4);
  expect((await rows.first().locator(".waiting-row > span").first().boundingBox())!.width).toBeGreaterThan(250);
});

test("the page is not ready before the pen has drawn what is on screen", async ({ page }) => {
  // Safari answers the observer of what is near late, after the first rendering of many tiles.
  // Here every browser does.
  await page.addInitScript(() => {
    const Real = window.IntersectionObserver;
    window.IntersectionObserver = class extends Real {
      constructor(tell: IntersectionObserverCallback, options?: IntersectionObserverInit) {
        super((entries, observer) => { setTimeout(() => tell(entries, observer), 500); }, options);
      }
    };
  });
  await page.goto("/#/apps");
  await expect(page.getByTestId("program-tile").first()).toBeVisible();
  const drawn = await page.evaluate(async () => {
    await window.page!.ready();
    return document.querySelectorAll('[data-testid="program-tile"][data-drawn]').length;
  });
  expect(drawn).toBeGreaterThan(0);
});

test("an answer of the observer from while a tile was held back does not count after it is drawn", async ({ page }) => {
  // The tiles are hung while a part above them still loads, so the observer's first answer says
  // "not near". Here it arrives late, and the part arrives in between.
  await page.addInitScript(() => {
    const Real = window.IntersectionObserver;
    window.IntersectionObserver = class extends Real {
      constructor(tell: IntersectionObserverCallback, options?: IntersectionObserverInit) {
        super((entries, observer) => {
          if (entries.some((e) => e.target.closest('[data-testid="program-tile"]'))) (window as unknown as { answered: boolean }).answered = true;
          setTimeout(() => tell(entries, observer), 1500);
        }, options);
      }
    };
  });
  let release!: () => void;
  const held = new Promise<void>((done) => { release = done; });
  await page.route("**/api/relocation", async (route) => { await held; await route.continue(); });
  await page.goto("/#/apps");
  await page.waitForFunction(() => (window as unknown as { answered?: boolean }).answered);
  const tile = page.getByTestId("program-tile").first();
  await expect(tile).toBeHidden();
  release();
  await expect(tile).toBeVisible();
  const drawn = await page.evaluate(async () => {
    await window.page!.ready();
    return document.querySelectorAll('[data-testid="program-tile"][data-drawn]').length;
  });
  expect(drawn).toBeGreaterThan(0);
});
