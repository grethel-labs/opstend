// The page Subscriptions (docs/design-subscriptions.md), each path to its last button: set an entry,
// reveal, remove, add a service, the person's own page. Answers in the contract's shape.
import { expect, test, type Page } from "@playwright/test";
import { all, mine, viewerView } from "./subscriptions-fixtures";
import type { Subscriptions } from "../src/subscriptions/model";

test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

type Mock = { list: Subscriptions; own: Subscriptions; sent: { method: string; path: string; body: unknown }[]; fail?: { status: number; detail: string } };

async function mock(page: Page, role: "viewer" | "operator" | "admin" | "ai" = "admin", over: Partial<Mock> = {}): Promise<Mock> {
  const m: Mock = { list: role === "admin" ? all() : viewerView(), own: mine(), sent: [], ...over };
  await page.route("**/api/session", async (r) => { const res = await r.fetch(); await r.fulfill({ response: res, json: { ...(await res.json()), role } }); });
  await page.route("**/api/subscriptions", (r) => r.fulfill({ json: m.list }));
  await page.route("**/api/subscriptions/mine", (r) => r.fulfill({ json: m.own }));
  await page.route(/\/api\/subscriptions\/(household|mine|services)(\/.*)?$/, async (r) => {
    const req = r.request();
    const path = new URL(req.url()).pathname;
    if (req.method() === "GET") return r.fallback();
    m.sent.push({ method: req.method(), path, body: req.postDataJSON() });
    if (m.fail) return r.fulfill({ status: m.fail.status, json: { detail: m.fail.detail } });
    if (path.endsWith("/reveal")) return r.fulfill({ json: { field: req.postDataJSON().field, value: "made-up-revealed-value" } });
    const [, , , who, id] = path.split("/");
    const target = who === "mine" ? m.own : m.list;
    if (who === "services") {
      const body = req.postDataJSON();
      for (const l of [m.list, m.own]) l.services.push({ ...body, own: true, holders: [], used_by: [] });
      return r.fulfill({ json: { ...body, own: true } });
    }
    const s = target.services.find((x) => x.id === id)!;
    const holder = who === "mine" ? "person:demo" : "household";
    if (req.method() === "DELETE") {
      s.holders = s.holders.filter((h) => h.holder !== holder);
      return r.fulfill({ json: { removed: true } });
    }
    // Like the API: fields not named stay.
    const before = s.holders.find((h) => h.holder === holder)?.filled ?? {};
    const typed = Object.keys(req.postDataJSON().fields);
    const filled = Object.fromEntries(s.fields.map((f) => [f, typed.includes(f) || !!before[f]]));
    const fields = s.fields.filter((f) => filled[f]);
    s.holders = [...s.holders.filter((h) => h.holder !== holder), { holder, found_in: who === "mine" ? "openbao-person" : "openbao-household", filled, changed_at: new Date().toISOString(), mine: who === "mine" }];
    return r.fulfill({ json: { holder, service: id, fields } });
  });
  return m;
}

const tile = (page: Page, id: string) => page.getByTestId(`sub-tile-${id}`);
const panel = (page: Page) => page.getByRole("dialog");

test("the lookup order, chips with counts, search and tiles with who has what", async ({ page }) => {
  await mock(page);
  await page.goto("/#/subscriptions");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Subscriptions");
  const steps = page.getByTestId("sub-steps").getByRole("listitem");
  await expect(steps).toHaveCount(3);
  await expect(steps.nth(0)).toContainText("skipped: Vaultwarden is not connected");
  await expect(steps.nth(2)).toContainText("OpenBao");
  await expect(page.getByTestId("sub-vault")).toContainText("Vaultwarden not connected");
  await expect(page.getByRole("button", { name: "All · 7" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "With an entry · 5" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Video · 2" })).toBeVisible();
  await expect(tile(page, "spotify")).toContainText("Sp");
  await expect(tile(page, "spotify")).toContainText("Household, anna");
  await expect(tile(page, "spotify")).toContainText("used by 1 application");
  await expect(tile(page, "netflix")).toContainText("not set");
  await expect(tile(page, "crunchyroll")).toContainText("incomplete");
  await expect(tile(page, "radio-paradise")).toContainText("added here");
  await expect(page.locator("img[src*=logo]")).toHaveCount(0);
  await page.getByRole("searchbox", { name: "Search services" }).fill("moviedb");
  await expect(page.locator("[data-testid^=sub-tile-]")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "All · 1" })).toBeVisible();
  await page.getByRole("searchbox", { name: "Search services" }).fill("");
  await page.getByRole("button", { name: "Music · 2" }).click();
  await expect(page.locator("[data-testid^=sub-tile-]")).toHaveCount(2);
  await page.getByRole("button", { name: "With an entry · 5" }).click();
  await expect(page.locator("[data-testid^=sub-tile-]")).toHaveCount(5);
});

// The password manager's card stands above the services. Arriving after them it pushed them
// down under the pointer, and a click that was under way was lost.
for (const [answer, fulfil] of [
  ["its state", null],
  ["that there is no such card", { status: 404, json: { detail: "Not Found" } }],
  ["a failure", { status: 500, json: { detail: "broken" } }],
] as const) test(`the services appear once the password manager has answered with ${answer}, and stay where they are`, async ({ page }) => {
  await mock(page);
  let release: () => void = () => undefined;
  const held = new Promise<void>((r) => { release = r; });
  await page.route("**/api/subscriptions/vault", async (r) => { await held; await (fulfil ? r.fulfill(fulfil) : r.continue()); });
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-steps")).toBeVisible();
  await expect(page.getByTestId("loading")).toBeVisible();
  await expect(tile(page, "crunchyroll")).toBeHidden();
  release();
  await expect(tile(page, "crunchyroll")).toBeVisible();
  const first = (await tile(page, "crunchyroll").boundingBox())!.y;
  await expect(page.getByTestId("loading")).toHaveCount(0);
  if (!fulfil) await expect(page.getByTestId("sub-vault-card")).toBeVisible();
  expect((await tile(page, "crunchyroll").boundingBox())!.y).toBe(first);
});

test("an administrator sets the household's entry; the tile says so only after the server stored it", async ({ page }) => {
  const m = await mock(page);
  let release: () => void = () => undefined;
  const held = new Promise<void>((r) => { release = r; });
  await page.route("**/api/subscriptions/household/netflix", async (r) => { await held; await r.fallback(); });
  await page.goto("/#/subscriptions");
  await tile(page, "netflix").click();
  await expect(panel(page)).toContainText("Nobody has an entry for Netflix yet.");
  await panel(page).getByRole("button", { name: "Set for the household" }).click();
  await panel(page).getByLabel("User name").fill("household@example.org");
  await panel(page).getByLabel("Password").fill("made-up-lab-password");
  await expect(panel(page).getByLabel("Password")).toHaveAttribute("type", "password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  await expect(panel(page).getByRole("button", { name: "Saving …" })).toBeDisabled();
  await expect(tile(page, "netflix")).toContainText("not set"); // nothing is shown as stored before it is
  release();
  await expect(panel(page).getByTestId("sub-holder-household")).toContainText("OpenBao");
  await expect(panel(page).getByTestId("sub-holder-household")).toContainText("User name ✓");
  await expect(tile(page, "netflix")).toContainText("Household");
  expect(m.sent).toEqual([{ method: "PUT", path: "/api/subscriptions/household/netflix", body: { fields: { username: "household@example.org", password: "made-up-lab-password" } } }]);
  expect(await page.content()).not.toContain("made-up-lab-password");
});

test("changing an entry sends only the fields typed; the others stay", async ({ page }) => {
  const m = await mock(page);
  await page.goto("/#/subscriptions");
  await tile(page, "crunchyroll").click();
  await expect(panel(page).getByTestId("sub-holder-household")).toContainText("Password missing");
  await panel(page).getByTestId("sub-holder-household").getByRole("button", { name: "Change" }).click();
  await panel(page).getByLabel("Password").fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  await expect(panel(page).getByTestId("sub-holder-household")).not.toContainText("missing");
  expect(m.sent[0].body).toEqual({ fields: { password: "made-up-lab-password" } });
});

test("an administrator reveals a household field, never a person's", async ({ page }) => {
  const m = await mock(page);
  await page.goto("/#/subscriptions");
  await tile(page, "spotify").click();
  const household = panel(page).getByTestId("sub-holder-household");
  await household.getByRole("button", { name: "Show Password" }).click();
  await expect(household).toContainText("made-up-revealed-value");
  await household.getByRole("button", { name: "Hide" }).click();
  await expect(household).not.toContainText("made-up-revealed-value");
  const anna = panel(page).getByTestId("sub-holder-person:anna");
  await expect(anna).toContainText("Only anna sees the values on OpsTend's pages.");
  await expect(anna.getByRole("button")).toHaveCount(0);
  await expect(panel(page).getByTestId("sub-used")).toContainText("Music Assistant");
  await expect(panel(page).getByTestId("sub-used").getByRole("link")).toHaveAttribute("href", "#/apps/music-assistant?tab=config");
  expect(m.sent).toEqual([{ method: "POST", path: "/api/subscriptions/household/spotify/reveal", body: { field: "password" } }]);
});

test("removing asks once more and leaves the applications their value", async ({ page }) => {
  const m = await mock(page);
  await page.goto("/#/subscriptions");
  await tile(page, "tmdb").click();
  await panel(page).getByTestId("sub-holder-household").getByRole("button", { name: "Remove" }).click();
  await expect(panel(page)).toContainText("Applications that use it keep the value they have.");
  await panel(page).getByRole("button", { name: "Remove for good" }).click();
  await expect(panel(page)).toContainText("Nobody has an entry for");
  await expect(tile(page, "tmdb")).toContainText("not set");
  expect(m.sent).toEqual([{ method: "DELETE", path: "/api/subscriptions/household/tmdb", body: null }]);
});

test("OpenBao out of reach: the entry waits and nothing claims it was stored", async ({ page }) => {
  await mock(page, "admin", { fail: { status: 503, detail: "OpenBao cannot be reached." } });
  await page.goto("/#/subscriptions");
  await tile(page, "netflix").click();
  await panel(page).getByRole("button", { name: "Set for the household" }).click();
  await panel(page).getByLabel("User name").fill("x");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  await expect(panel(page).getByRole("alert")).toContainText("Waits for OpenBao: OpenBao cannot be reached.");
  await expect(tile(page, "netflix")).toContainText("not set");
});

test("an administrator adds a service of the fleet's own; it is there at once", async ({ page }) => {
  const m = await mock(page);
  await page.goto("/#/subscriptions");
  await page.getByRole("button", { name: "Add a service" }).click();
  const d = page.getByRole("dialog");
  await d.getByLabel("Name", { exact: true }).fill("\u00d61 Klassik");
  await expect(d.getByLabel("Id", { exact: true })).toHaveValue("o1-klassik");
  await d.getByLabel("Category").selectOption("music");
  await d.getByLabel("Addresses it signs in at").fill("oe1.orf.at, orf.at");
  await d.getByLabel("API key").check();
  await d.getByRole("button", { name: "Add" }).click();
  await expect(tile(page, "o1-klassik")).toContainText("added here");
  expect(m.sent).toEqual([{ method: "POST", path: "/api/subscriptions/services", body: { id: "o1-klassik", name: "\u00d61 Klassik", category: "music", domains: ["oe1.orf.at", "orf.at"], fields: ["username", "password", "api_key"] } }]);
});

test("a viewer reads the household and themselves, nothing to change", async ({ page }) => {
  await mock(page, "viewer");
  await page.goto("/#/subscriptions");
  await expect(tile(page, "spotify")).toContainText("Household");
  await expect(tile(page, "spotify")).not.toContainText("anna");
  await expect(tile(page, "disney-plus")).toContainText("not set");
  await expect(page.getByRole("button", { name: "Add a service" })).toHaveCount(0);
  await tile(page, "spotify").click();
  await expect(panel(page).getByRole("button", { name: /Set|Change|Show|Remove/ })).toHaveCount(0);
});

test("My subscriptions: a person sets, reveals and removes their own entry", async ({ page }) => {
  const m = await mock(page, "operator");
  await page.goto("/#/subscriptions/mine");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("My subscriptions");
  await expect(tile(page, "audible")).toContainText("You");
  await tile(page, "netflix").click();
  await panel(page).getByRole("button", { name: "Set for me" }).click();
  await panel(page).getByLabel("User name").fill("me@example.org");
  await panel(page).getByLabel("Password").fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  await expect(panel(page).getByTestId("sub-holder-person:demo")).toContainText("Password ✓");
  await panel(page).getByTestId("sub-holder-person:demo").getByRole("button", { name: "Show Password" }).click();
  await expect(panel(page)).toContainText("made-up-revealed-value");
  await panel(page).getByTestId("sub-holder-person:demo").getByRole("button", { name: "Remove" }).click();
  await panel(page).getByRole("button", { name: "Remove for good" }).click();
  await expect(tile(page, "netflix")).toContainText("not set");
  expect(m.sent.map((s) => `${s.method} ${s.path}`)).toEqual([
    "PUT /api/subscriptions/mine/netflix", "POST /api/subscriptions/mine/netflix/reveal", "DELETE /api/subscriptions/mine/netflix",
  ]);
  await expect(page.getByRole("button", { name: "Set for the household" })).toHaveCount(0);
});

test("a person is asked before an application gets their entry, and answers", async ({ page }) => {
  const own = { ...mine(), agreements: [{ id: "demo:films:netflix", application: "films", name: "Films", service: "netflix", service_name: "Netflix", state: "asked" as const, by_name: "carl" }] };
  await mock(page, "viewer", { own });
  const answers: unknown[] = [];
  await page.route("**/api/subscriptions/agreements/*", (r) => { answers.push(r.request().postDataJSON()); return r.fulfill({ json: {} }); });
  await page.goto("/#/subscriptions/mine");
  await expect(page.getByTestId("sub-agreement-asked")).toContainText("May Films use your Netflix entry?");
  await expect(page.getByTestId("sub-agreement-asked")).toContainText("carl asked.");
  await page.getByRole("button", { name: "Agree", exact: true }).click();
  await expect.poll(() => answers).toEqual([{ agree: true }]);
});

test("an agreement is taken back only after what stops working was said", async ({ page }) => {
  const own = { ...mine(), agreements: [{ id: "demo:films:netflix", application: "films", name: "Films", service: "netflix", service_name: "Netflix", state: "agreed" as const, by_name: "", can_take_back: true, removable: true }] };
  await mock(page, "viewer", { own });
  const sent: unknown[] = [];
  await page.route("**/api/subscriptions/agreements/*/withdraw", (r) => { sent.push(r.request().postDataJSON()); return r.fulfill({ json: { job: null } }); });
  await page.goto("/#/subscriptions/mine");
  await page.getByRole("button", { name: "Take back", exact: true }).click();
  await expect(page.getByTestId("sub-agreement-agreed")).toContainText("Films keeps the value it has and keeps running.");
  await expect(page.getByTestId("sub-agreement-agreed")).toContainText("change it at its provider");
  expect(sent).toEqual([]);
  await page.getByRole("button", { name: "Take back and remove the value" }).click();
  await expect.poll(() => sent).toEqual([{ remove: true }]);
});

test("a yes that was taken back stays on the page and can be given again", async ({ page }) => {
  const own = { ...mine(), agreements: [{ id: "demo:films:netflix", application: "films", name: "Films", service: "netflix", service_name: "Netflix", state: "declined" as const, by_name: "", answered_at: "2026-03-04T10:00:00+00:00" }] };
  await mock(page, "viewer", { own });
  const answers: unknown[] = [];
  await page.route("**/api/subscriptions/agreements/*", (r) => { answers.push(r.request().postDataJSON()); return r.fulfill({ json: {} }); });
  await page.goto("/#/subscriptions/mine");
  await expect(page.getByTestId("sub-agreement-declined")).toContainText("Taken back on 2026-03-04. Films keeps the old value.");
  await page.getByRole("button", { name: "Agree again" }).click();
  await expect.poll(() => answers).toEqual([{ agree: true }]);
});

test("an account outside the Directory is told how to get subscriptions of its own", async ({ page }) => {
  await mock(page, "operator", { own: mine("") });
  await page.goto("/#/subscriptions/mine");
  await expect(page.getByTestId("sub-no-person")).toContainText("Sign in with your Directory account");
  await tile(page, "netflix").click();
  await expect(panel(page).getByRole("button", { name: "Set for me" })).toHaveCount(0);
});

test("the navigation: Subscriptions under Care for administrators, My subscriptions for everyone", async ({ page }) => {
  await mock(page, "admin");
  await page.goto("/#/");
  const nav = page.getByRole("navigation", { name: "Main navigation" });
  await expect(nav.getByRole("link", { name: "Subscriptions", exact: true })).toBeVisible();
  await expect(nav.getByRole("link", { name: "My subscriptions" })).toBeVisible();
  await page.goto("/#/subscriptions/mine");
  await expect(nav.getByRole("link", { name: "My subscriptions" })).toHaveAttribute("aria-current", "page");
  await expect(nav.getByRole("link", { name: "Subscriptions", exact: true })).not.toHaveAttribute("aria-current", "page");
  await page.unrouteAll();
  await mock(page, "viewer");
  await page.goto("/#/");
  await page.reload();
  await expect(nav.getByRole("link", { name: "Subscriptions", exact: true })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "My subscriptions" })).toBeVisible();
  await page.unrouteAll();
  await mock(page, "ai");
  await page.reload();
  await nav.getByRole("link", { name: "My subscriptions" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("My subscriptions");
  await expect(nav.getByRole("link", { name: "My subscriptions" })).toHaveAttribute("aria-current", "page");
  await expect(nav.getByRole("link", { name: "My API keys" })).not.toHaveAttribute("aria-current", "page");
});

test("an application that guesses its clone address offers the right one", async ({ page }) => {
  await page.route("**/api/workloads/media-library", async (r) => { const res = await r.fetch(); await r.fulfill({ response: res, json: { ...(await res.json()), jobs: [], clone_address: { address: "192.0.2.10", port: "2222" } } }); });
  const sent: unknown[] = [];
  await page.route("**/api/workloads/media-library/settings", (r) => { sent.push(r.request().postDataJSON()); return r.fulfill({ status: 409, json: { detail: "not in the demo" } }); });
  await page.goto("/#/apps/media-library");
  await expect(page.getByTestId("app-clone-address")).toContainText("SSH answers at 192.0.2.10:2222.");
  await page.getByRole("button", { name: "Set this address" }).click();
  await expect.poll(() => sent).toEqual([{ settings: { address: "192.0.2.10", port: "2222" } }]);
});
