// A subscription credential on the tab Settings and secrets: whose entry it takes, what is off at the
// source, choosing another entry or "Type it instead", and what the server refuses (common.md 10:16, 14:12).
import { expect, test, type Page } from "@playwright/test";
import { config, configJob } from "./config-fixtures";
import { all, viewerView } from "./subscriptions-fixtures";
import type { AppConfig, ConfigItem } from "../src/config/types";
import type { Subscriptions } from "../src/subscriptions/model";

const TAB = "/#/apps/mqtt-broker?tab=config";
test.use({ serviceWorkers: "block" });

// A page still loads while its test ends; the answers set up here must not outlive it.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const spotify = (over: Partial<NonNullable<ConfigItem["subscription"]>> = {}): ConfigItem => ({
  name: "spotify_password", label: "Spotify password", help: "", type: "secret", options: [], value: null, set: true, required: false,
  origin: "subscription", editable: true, why_not: null, revealable: false, changed_at: null,
  targets: [{ kind: "env", name: "SPOTIFY_PASSWORD", service: "broker" }],
  subscription: { service: "spotify", field: "password", bound_to: "person:anna", found_in: "openbao-person", state: null, note: null, ...over },
});
const withSpotify = (over: Partial<NonNullable<ConfigItem["subscription"]>> = {}): AppConfig => ({
  ...config, blocks: config.blocks.map((b) => (b.kind === "subscriptions" ? { ...b, items: [...b.items, spotify(over)] } : b)),
});

type Mock = { sent: unknown[]; fail?: { status: number; detail: string } };
async function mock(page: Page, role: string, cfg: AppConfig, subs: Subscriptions, over: Partial<Mock> = {}): Promise<Mock> {
  const m: Mock = { sent: [], ...over };
  await page.route("**/api/session", async (r) => { const res = await r.fetch(); await r.fulfill({ response: res, json: { ...(await res.json()), role } }); });
  await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: cfg }));
  await page.route("**/api/subscriptions", (r) => r.fulfill({ json: subs }));
  await page.route("**/api/workloads/mqtt-broker", async (r) => {
    const res = await r.fetch();
    if (!res.ok()) return r.fulfill({ response: res });
    const body = await res.json();
    body.jobs = (body.jobs ?? []).filter((j: { steps: { action: string }[] }) => !j.steps.some((s) => s.action === "workload.configure"));
    await r.fulfill({ response: res, json: body });
  });
  await page.route("**/api/workloads/mqtt-broker/settings", async (r) => {
    m.sent.push(r.request().postDataJSON());
    if (m.fail) return r.fulfill({ status: m.fail.status, json: { detail: m.fail.detail } });
    await r.fulfill({ json: configJob("previewed") });
  });
  await page.route("**/api/jobs/job-config-1", (r) => r.fulfill({ json: { events: [], job: configJob("previewed") } }));
  return m;
}
const row = (page: Page, name: string) => page.getByTestId(`cfg-row-${name}`);
const band = (page: Page) => page.getByTestId("cfg-band");

test("a user name the server answers is shown; another person's, which it does not, is not", async ({ page }) => {
  const user = (value: string | null): AppConfig => ({
    ...config, blocks: config.blocks.map((b) => (b.kind === "subscriptions"
      ? { ...b, items: [...b.items, { ...spotify({ field: "username" }), name: "spotify_user", label: "Spotify user name", value }] } : b)),
  });
  await mock(page, "admin", user("made-up-name"), all());
  await page.goto(TAB);
  await expect(row(page, "spotify_user").locator(".cfg-value")).toHaveText("made-up-name");
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await mock(page, "admin", user(null), all());
  await page.reload();
  await expect(row(page, "spotify_user")).toContainText("Spotify · anna's entry · found in OpenBao");
  await expect(row(page, "spotify_user").locator(".cfg-value")).toHaveCount(0);
});

test("a bound credential says whose entry and where it is found; an administrator binds another person's entry", async ({ page }) => {
  const m = await mock(page, "admin", withSpotify(), all());
  await page.goto(TAB);
  await expect(row(page, "tmdb_key")).toContainText("The Movie Database (TMDB) · the household's entry · found in OpenBao");
  await expect(row(page, "spotify_password")).toContainText("Spotify · anna's entry · found in OpenBao");
  const choose = page.locator('[name="cfg-bind-spotify"]');
  await expect(choose.locator("option")).toHaveText(["The household's entry", "anna's entry", "Type it instead"]);
  await choose.selectOption("person:anna");
  await expect(page.getByTestId("cfg-bind-note-spotify")).toHaveCount(0); // what is bound now needs no word
  await choose.selectOption("household");
  await expect(band(page)).toContainText("1 change is not applied yet.");
  await expect(page.getByTestId("cfg-changes")).toContainText("Spotify: the household's entry instead of anna's entry");
  await page.getByRole("button", { name: "Apply" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  expect(m.sent).toEqual([{ settings: {}, secrets: {}, subscriptions: { spotify: "household" } }]);
});

test("Type it instead opens the value; it goes with the binding typed, and going back drops what was typed", async ({ page }) => {
  const m = await mock(page, "operator", config, viewerView());
  await page.goto(TAB);
  const choose = page.locator('[name="cfg-bind-tmdb"]');
  await choose.selectOption("typed");
  await page.locator('[name="cfg-tmdb_key"]').fill("made-up-lab-key");
  await expect(page.locator('[name="cfg-tmdb_key"]')).toHaveAttribute("type", "password");
  await expect(page.getByTestId("cfg-changes")).toContainText("The Movie Database (TMDB): typed in instead of the household's entry");
  await choose.selectOption("household");
  await expect(page.locator('[name="cfg-tmdb_key"]')).toHaveCount(0);
  await expect(band(page)).toHaveCount(0);
  await choose.selectOption("typed");
  await page.locator('[name="cfg-tmdb_key"]').fill("made-up-lab-key");
  await page.getByRole("button", { name: "Apply" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  expect(m.sent).toEqual([{ settings: {}, secrets: { tmdb_key: "made-up-lab-key" }, subscriptions: { tmdb: "typed" } }]);
});

test("an operator sees a binding to somebody else and may change it only to the household, themselves or typed", async ({ page }) => {
  const subs = viewerView();
  subs.services = subs.services.map((s) => (s.id === "spotify" ? { ...s, holders: [...s.holders, { holder: "person:ben", found_in: "openbao-person", filled: { username: true, password: true }, changed_at: new Date().toISOString(), mine: true }] } : s));
  await mock(page, "operator", withSpotify(), subs);
  await page.goto(TAB);
  await page.locator('[name="cfg-bind-spotify"]').selectOption("person:ben");
  await expect(page.getByTestId("cfg-bind-note-spotify")).toHaveCount(0); // one's own entry
  await page.locator('[name="cfg-bind-spotify"]').selectOption("person:anna");
  await expect(row(page, "spotify_password")).toContainText("anna's entry");
  const options = page.locator('[name="cfg-bind-spotify"] option');
  await expect(options).toHaveText(["The household's entry", "Your entry", "anna's entry (bound now)", "Type it instead"]);
  await expect(page.locator('[name="cfg-bind-spotify"]')).toHaveValue("person:anna");
});

test("what is off at the source is said with the server's sentence", async ({ page }) => {
  await mock(page, "viewer", withSpotify({ state: "gone", found_in: "gone", note: "anna's entry for Spotify is gone; the application keeps its value." }), viewerView());
  await page.goto(TAB);
  await expect(row(page, "spotify_password")).toContainText("Gone at the source");
  await expect(row(page, "spotify_password")).toContainText("anna's entry for Spotify is gone; the application keeps its value.");
  await expect(page.locator('[name="cfg-bind-spotify"]')).toHaveCount(0); // a viewer chooses nothing
});

for (const [status, detail] of [
  [503, "The password manager cannot be read right now."],
  [403, "Only an administrator or anna may bind anna's entry."],
  [422, "This setting takes its value from a subscription; choose Type it instead."],
] as const) {
  test(`a refused binding (${status}) says the server's sentence and that nothing changed`, async ({ page }) => {
    await mock(page, "admin", withSpotify(), all(), { fail: { status, detail } });
    await page.goto(TAB);
    await page.locator('[name="cfg-bind-spotify"]').selectOption("household");
    await page.getByRole("button", { name: "Apply" }).click();
    await expect(page.getByText(`${detail} Nothing was changed.`)).toBeVisible();
    await expect(page.getByRole("button", { name: "Approve and run" })).toHaveCount(0);
  });
}

test("an administrator binding another person's entry is told that the person sees it under My subscriptions", async ({ page }) => {
  const subs = all();
  subs.services = subs.services.map((s) => (s.id === "tmdb" ? { ...s, holders: [...s.holders, { holder: "person:anna", found_in: "openbao-person", filled: { api_key: true }, changed_at: new Date().toISOString(), mine: false }] } : s));
  await mock(page, "admin", config, subs);
  await page.goto(TAB);
  await page.locator('[name="cfg-bind-tmdb"]').selectOption("person:anna");
  await expect(page.getByTestId("cfg-bind-note-tmdb")).toHaveText("The application gets the value of anna; anna sees this under My subscriptions.");
});

test("the block says the order OpsTend looks up in; without a password manager only OpenBao", async ({ page }) => {
  const subs = all();
  await mock(page, "admin", config, { ...subs, vault: { connected: true, last_sync: null } });
  await page.goto(TAB);
  await expect(page.getByText("Looked up in the password manager first, then in OpenBao; in each, the person's entry before the household's.")).toBeVisible();
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await mock(page, "admin", config, { ...subs, vault: { connected: false, last_sync: null } });
  await page.reload();
  await expect(page.getByText("Looked up in OpenBao, the person's entry before the household's.")).toBeVisible();
});
