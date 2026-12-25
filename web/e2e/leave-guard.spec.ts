// Every page with a save band asks once before it is left with something typed (opstend#885);
// several forms on one page make one question with one count. The settings of an application
// have their own tests in app-config-leave.spec.ts. Nothing is saved on the shared demo: saves
// are answered here.
import { expect, test, type Page } from "@playwright/test";

test.use({ serviceWorkers: "block" });
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const question = (page: Page) => page.getByRole("dialog", { name: "Leave this page?" });
const stay = (page: Page) => question(page).getByRole("button", { name: "Stay" });
const leaveIt = (page: Page) => question(page).getByRole("button", { name: "Leave and drop them" });
const home = (page: Page) => page.getByRole("link", { name: "OpsTend", exact: true }).first();
const field = (page: Page, name: string) => page.locator(`[name="${name}"]`);

/** The answer of the demo, with something changed in it. */
async function changed(page: Page, url: string, change: (body: any) => void) { // eslint-disable-line @typescript-eslint/no-explicit-any
  await page.route(url, async (r) => {
    const res = await r.fetch();
    const body = await res.json();
    change(body);
    await r.fulfill({ response: res, json: body });
  });
}

/** The demo runs the service itself; the form for one's own shows otherwise. */
const ownService = (page: Page) => changed(page, "**/api/vulnerability-data", (body) => { body.provider = "none"; });

async function storage(page: Page) {
  const location = (id: string, name: string) => ({
    id, name, kind: "webdav", target: {}, where: "https://example.com/copies", use: "backup", append_only: false, own_repository_key: false, needs_sign_in: false,
    checked: { ok: true, at: new Date().toISOString(), free_bytes: 5e9, total_bytes: 1e12 }, created_at: "2026-12-01T00:00:00+00:00",
  });
  await page.route("**/api/storage", (r) => r.fulfill({ json: { locations: [location("aa11", "First"), location("bb22", "Second")], rules: { backup_targets: [{ location: "aa11", keep: { daily: 7, weekly: 4, monthly: 6 } }] }, applications: [] } }));
}

/** A page with a form: where it is, how something is typed there, and what still holds it. */
type Case = { name: string; at: string; before?: (page: Page) => Promise<unknown>; type: (page: Page) => Promise<unknown>; kept: (page: Page) => Promise<unknown> };

const filled = (name: string, at: string, locate: (page: Page) => ReturnType<Page["locator"]>, value: string, before?: Case["before"]): Case => ({
  name, at, before,
  type: (page) => locate(page).fill(value),
  kept: (page) => expect(locate(page)).toHaveValue(value),
});

const cases: Case[] = [
  filled("the automation settings", "/settings?tab=automation", (p) => p.getByLabel("Cooldown (min)"), "137"),
  filled("the notification settings", "/settings?tab=notifications", (p) => field(p, "notifications-token"), "not-a-real-token"),
  filled("the old copy on the storage settings", "/settings?tab=storage", (p) => p.getByLabel("Days the old copy of a moved application is kept"), "31"),
  filled("the backup targets", "/settings?tab=storage", (p) => p.locator('[data-el="storage/rules/aa11/daily"] input'), "9", storage),
  filled("the vulnerability data service", "/apps/system", (p) => field(p, "vulnerability-address"), "https://advisories.example.org", ownService),
  filled("how often to look", "/apps/sources", (p) => p.getByLabel("Look every"), "7"),
  filled("the catalog sources", "/apps/sources", (p) => p.getByTestId("catalog-sources").getByLabel("Topic").first(), "another-topic"),
  {
    name: "the AI settings", at: "/settings?tab=ai",
    type: async (p) => { await p.locator('[data-el="ai/permissions/run"]').waitFor(); await p.evaluate(async () => { await window.page!.ready(); const on = window.page!.find("ai/permissions/run")!.value === "true"; await window.page!.invoke("ai/permissions/run", "set", !on); }); },
    kept: (p) => expect(p.getByRole("region", { name: "Unsaved changes" })).toContainText("1 change, not saved"),
  },
  {
    name: "the rules of a host", at: "/hosts/linux%3Anuc-c",
    type: async (p) => { const select = field(p, "update-mode"); await select.selectOption((await select.inputValue()) === "manual" ? "all" : "manual"); },
    kept: (p) => expect(p.getByRole("region", { name: "Unsaved changes" })).toContainText("1 change, not saved"),
  },
];

for (const c of cases)
  test(`${c.name}: asks once, Stay keeps what is typed, Leave drops it`, async ({ page }) => {
    await c.before?.(page);
    await page.goto(`/#${c.at}`);
    await c.type(page);
    await expect(page.getByRole("region", { name: "Unsaved changes" })).toBeVisible();
    await home(page).click();
    await expect(question(page)).toHaveCount(1);
    await expect(stay(page)).toBeFocused();
    await stay(page).click();
    await expect(question(page)).toBeHidden();
    await c.kept(page);
    await home(page).click();
    await leaveIt(page).click();
    await expect(page).toHaveURL(/#\/$/);
    await expect(question(page)).toBeHidden();
  });

test("two forms on one page make one question with the sum; back, forward and reload ask too", async ({ page }) => {
  const asks: string[] = [];
  page.on("dialog", (d) => { asks.push(d.type()); void d.dismiss(); });
  await page.goto("/#/");
  await page.goto("/#/apps/sources");
  await page.getByLabel("Look every").fill("7");
  await page.getByTestId("catalog-sources").getByLabel("Topic").first().fill("another-topic");
  await page.evaluate(() => history.back());
  await expect(question(page)).toContainText("2 changes, not saved");
  await stay(page).click();
  await page.evaluate(() => location.reload());
  await expect.poll(() => asks).toEqual(["beforeunload"]);
  await expect(page.getByLabel("Look every")).toHaveValue("7");
  await page.evaluate(() => history.back());
  await leaveIt(page).click();
  await expect(page).toHaveURL(/#\/$/);
  await page.reload();
  expect(asks).toEqual(["beforeunload"]);
});

test("another tab of the settings asks, and so does a move Zorec makes", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  await page.getByLabel("Cooldown (min)").fill("137");
  await page.evaluate(() => window.page!.invoke("settings/tabs/general", "open"));
  await expect(question(page)).toBeVisible();
  await stay(page).click();
  await page.evaluate(() => window.page!.invoke("nav/jobs", "open"));
  await expect(question(page)).toBeVisible();
  await stay(page).click();
  await expect(page.getByLabel("Cooldown (min)")).toHaveValue("137");
});

test("a save that made a job asks nothing, until something is changed again", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  const cooldown = page.getByLabel("Cooldown (min)");
  await cooldown.fill("139");
  await page.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Save", exact: true }).click();
  // "Cancel" leaves the job waiting under Jobs: it holds the value.
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("Not changed yet: the job waits under Jobs.")).toBeVisible();
  await home(page).click();
  await expect(page).toHaveURL(/#\/$/);
  await expect(question(page)).toBeHidden();
  await page.goto("/#/settings?tab=automation");
  await page.getByLabel("Cooldown (min)").fill("141");
  await page.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Save", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await page.getByLabel("Cooldown (min)").fill("142");
  await home(page).click();
  await expect(question(page)).toBeVisible();
  // Withdraw only the jobs of this test; other files share the demo.
  const jobs = await (await page.request.get("/api/jobs")).json();
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  for (const job of jobs.filter((j: { state: string; steps: { effect: string }[] }) => j.state === "awaiting_approval" && j.steps.some((s) => /→ (139|141)\b/.test(s.effect))))
    await page.request.post(`/api/jobs/${job.id}/reject`, { headers, data: { reason: "" } });
});

test("a save the server refuses still asks", async ({ page }) => {
  await page.route("**/api/settings/changes", (r) => r.fulfill({ status: 409, json: { detail: "Nothing would change." } }));
  await page.goto("/#/settings?tab=automation");
  await page.getByLabel("Cooldown (min)").fill("143");
  const band = page.getByRole("region", { name: "Unsaved changes" });
  await band.getByRole("button", { name: "Save", exact: true }).click();
  await expect(band).toContainText("Nothing would change.");
  await home(page).click();
  await expect(question(page)).toBeVisible();
});

test("the update rule, the backups and the recovery of an application ask as well", async ({ page }) => {
  await changed(page, "**/api/workloads/kuma/backups", (body) => { body.volumes = body.volumes.length ? body.volumes : ["data"]; });
  await page.goto("/#/apps/kuma");
  const enabled = field(page, "backup-enabled");
  await enabled.click();
  await field(page, "recovery-policy").selectOption({ index: (await field(page, "recovery-policy").evaluate((s: HTMLSelectElement) => s.selectedIndex)) === 0 ? 2 : 0 });
  await home(page).click();
  await expect(question(page)).toContainText("2 changes, not saved");
  await stay(page).click();
  for (const band of await page.getByRole("region", { name: "Unsaved changes" }).all()) await expect(band).toBeVisible();
});
