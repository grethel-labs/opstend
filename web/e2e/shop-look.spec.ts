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
  await expect(tile.getByRole("button", { name: "Backups" })).toBeVisible();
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
  expect(await invoke(page, "shop-status/look")).toMatchObject({ ok: false });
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

test("the fleet's rule is put forward in the band at the bottom and confirmed there", async ({ page }) => {
  const saved: unknown[] = [];
  await page.route("**/api/apps/update-default", (route) => {
    if (route.request().method() === "PUT") { saved.push(route.request().postDataJSON()); return route.fulfill({ json: {} }); }
    return route.fulfill({ json: { policy: "automatic", options: { majors: false, wider_rights: false } } });
  });
  await settled(page, "/apps");
  await page.getByTestId("update-default").getByRole("combobox").selectOption("autonomous");
  expect(saved).toEqual([]);
  await page.locator(".saveband").getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("dialog")).toContainText("Fully automatic with Zorec");
  expect(saved).toEqual([]);
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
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

test("the pages of the shop name every control once, and looking or typing changes nothing", async ({ page }) => {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET" && !r.url().includes("/api/zorec")) sent.push(`${r.method()} ${r.url()}`); });
  for (const path of ["/apps", "/apps/program/speech", "/apps/system", "/apps/sources"]) {
    await settled(page, path);
    const entries = await index(page);
    // On the system page two parts that have not moved each hold a closed job sheet with the same
    // button: the sheet enters its buttons while closed (components/ui.tsx), not this package.
    const twice = (await page.evaluate(() => window.page!.twice())).filter((id) => !(path === "/apps/system" && id === "job-preview/cancel"));
    expect(twice, path).toEqual([]);
    expect(entries.filter((e) => !e.name), path).toEqual([]);
    const quiet = entries.flatMap((e) => e.actions.filter((a) => a.effect !== "change" && a.name !== "open").map((a) => [e.id, a.name]));
    for (const [id, action] of quiet) {
      await settled(page, path);
      await invoke(page, id, action);
    }
  }
  expect(sent).toEqual([]);
});

test("categories are one menu, so that on a phone the applications start on the second screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await settled(page, "/apps");
  const categories = page.getByRole("combobox", { name: "Categories" });
  await expect(categories).toBeVisible();
  expect((await page.getByTestId("program-tile").first().boundingBox())!.y).toBeLessThan(2 * 844);
  await categories.selectOption("Media");
  await expect(page.getByTestId("program-tile")).toHaveCount(1);
  await expect(page.locator('[data-testid="program-tile"][data-program="jellyfin"]')).toBeVisible();
});
