// The page Subscriptions with the password manager: its card for administrators, entries kept in
// Vaultwarden, "Read now", and the jobs that adjust the applications after a change (common.md
// 11:39, 14:09; the answers of PUT/DELETE/sync with `jobs` come with I's #540).
import { expect, test, type Page } from "@playwright/test";
import { configJob } from "./config-fixtures";
import { all, mine, viewerView } from "./subscriptions-fixtures";
import type { Subscriptions } from "../src/subscriptions/model";
import type { VaultStatus } from "../src/subscriptions/VaultCard";

test.use({ serviceWorkers: "block" });

// A page still loads while its test ends; the answers set up here must not outlive it.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const status = (over: Partial<VaultStatus> = {}): VaultStatus => ({
  connected: false, state: "setup", organisation: "", collections: [], last_sync: null, needs_you: [], ...over,
});
type Mock = { sent: { method: string; path: string; body: unknown }[]; vault: VaultStatus; jobs: string[]; fail?: { status: number; detail: string } };

async function mock(page: Page, role: string, list: Subscriptions, own: Subscriptions = mine(), over: Partial<Mock> = {}): Promise<Mock> {
  const m: Mock = { sent: [], vault: status(), jobs: [], ...over };
  await page.route("**/api/session", async (r) => { const res = await r.fetch(); await r.fulfill({ response: res, json: { ...(await res.json()), role } }); });
  await page.route("**/api/subscriptions", (r) => r.fulfill({ json: list }));
  await page.route("**/api/subscriptions/mine", (r) => r.fulfill({ json: own }));
  await page.route("**/api/subscriptions/vault", async (r) => {
    const req = r.request();
    if (req.method() === "GET") return r.fulfill({ json: m.vault });
    m.sent.push({ method: req.method(), path: "/api/subscriptions/vault", body: req.postDataJSON() });
    if (m.fail) return r.fulfill({ status: m.fail.status, json: { detail: m.fail.detail } });
    return r.fulfill({ json: { job: "job-vault-1" } });
  });
  await page.route("**/api/subscriptions/sync", async (r) => {
    m.sent.push({ method: "POST", path: "/api/subscriptions/sync", body: null });
    return r.fulfill({ json: { connected: true, state: "ok", last_sync: new Date().toISOString(), changed: 2, jobs: m.jobs } });
  });
  await page.route(/\/api\/subscriptions\/(household|mine)\/[^/]+$/, async (r) => {
    const req = r.request();
    m.sent.push({ method: req.method(), path: new URL(req.url()).pathname, body: req.postDataJSON() });
    return r.fulfill({ json: req.method() === "DELETE" ? { removed: true, jobs: m.jobs } : { holder: "household", service: "spotify", fields: ["username", "password"], jobs: m.jobs } });
  });
  await page.route("**/api/jobs/job-vault-1", (r) => r.fulfill({ json: { events: [], job: { ...configJob("previewed"), id: "job-vault-1", title: "Connect the password manager", target: "subscriptions/vault" } } }));
  await page.route(/\/api\/jobs\/job-follow-\d$/, (r) => {
    const id = new URL(r.request().url()).pathname.split("/").pop()!;
    const target = id === "job-follow-1" ? "workload/music-assistant" : "workload/media-library";
    // One waits for approval, the other runs already.
    return r.fulfill({ json: { events: [], job: { ...configJob(id === "job-follow-1" ? "awaiting_approval" : "running"), id, target } } });
  });
  return m;
}
const card = (page: Page) => page.getByTestId("sub-vault-card");
const panel = (page: Page) => page.getByRole("dialog");

test("an administrator connects the password manager: the sign-in becomes a job, and the secrets leave the form", async ({ page }) => {
  const m = await mock(page, "admin", all());
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-vault-state")).toHaveText("Not connected");
  await expect(page.getByTestId("sub-vault-steps").getByRole("listitem")).toHaveCount(7);
  await card(page).getByLabel("Client ID").fill("user.made-up-lab-id");
  await card(page).getByLabel("Client secret", { exact: true }).fill("made-up-lab-secret");
  await card(page).getByLabel("Master password", { exact: true }).fill("made-up-lab-password");
  for (const f of ["Client secret", "Master password"]) {
    await expect(card(page).getByLabel(f, { exact: true })).toHaveAttribute("type", "password");
    await expect(card(page).getByLabel(f, { exact: true })).toHaveAttribute("autocomplete", "new-password");
  }
  await card(page).getByRole("button", { name: "Show what is typed in Master password" }).click();
  await expect(card(page).getByLabel("Master password", { exact: true })).toHaveAttribute("type", "text");
  await card(page).getByRole("button", { name: "Show what is typed in Master password" }).click();
  await expect(card(page).getByLabel("Master password", { exact: true })).toHaveAttribute("type", "password");
  await expect(page.getByTestId("sub-vault-steps")).toContainText("Until the job is approved, OpsTend keeps what you enter sealed; it is deleted if the job is refused or fails.");
  await card(page).getByRole("button", { name: "Connect as a job" }).click();
  await expect(page.getByRole("dialog")).toContainText("Connect the password manager");
  await expect(page.getByRole("button", { name: "Approve and run" })).toBeVisible(); // approved by a person, never by the page
  expect(m.sent).toEqual([{ method: "PUT", path: "/api/subscriptions/vault", body: { connected: true, organisation: "OpsTend", client_id: "user.made-up-lab-id", client_secret: "made-up-lab-secret", password: "made-up-lab-password" } }]);
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(card(page).getByLabel("Client secret", { exact: true })).toHaveValue("");
  await expect(card(page).getByLabel("Master password", { exact: true })).toHaveValue("");
  await expect(card(page).getByLabel("Client ID")).toHaveValue("user.made-up-lab-id");
});

for (const [status, detail] of [[422, "Give the personal API key of OpsTend's own account and its master password."], [409, "The password manager is being connected right now."]] as const) {
  test(`a refused sign-in (${status}) says why and empties the secrets too`, async ({ page }) => {
    await mock(page, "admin", all(), mine(), { fail: { status, detail } });
    await page.goto("/#/subscriptions");
    await card(page).getByLabel("Client ID").fill("user.made-up-lab-id");
    await card(page).getByLabel("Client secret", { exact: true }).fill("made-up-lab-secret");
    await card(page).getByLabel("Master password", { exact: true }).fill("made-up-lab-password");
    await card(page).getByRole("button", { name: "Connect as a job" }).click();
    await expect(page.getByText(detail)).toBeVisible();
    await expect(card(page).getByLabel("Client secret", { exact: true })).toHaveValue("");
    await expect(card(page).getByLabel("Master password", { exact: true })).toHaveValue("");
  });
}

test("every state of the password manager has its own words; what needs a person is listed", async ({ page }) => {
  const m = await mock(page, "admin", all());
  const words: Record<string, string> = {
    pending: "Not read yet", setup: "Not connected", sign_in_failed: "Sign-in refused",
    wrong_role: "Wrong role", unreachable: "Cannot be read", unsupported: "Not readable here", ok: "Connected",
  };
  for (const [state, label] of Object.entries(words)) {
    m.vault = status({ state: state as VaultStatus["state"], connected: state !== "setup", organisation: "OpsTend", collections: ["Household", "anna"], last_sync: state === "ok" ? new Date().toISOString() : null,
      needs_you: state === "ok" ? [{ kind: "ambiguous", collection: "Household", service: "spotify, deezer" }, { kind: "duplicate_collection", collection: "anna", service: null }] : [] });
    await page.goto(`/#/subscriptions?s=${state}`);
    await page.reload();
    await expect(page.getByTestId("sub-vault-state")).toHaveText(label);
  }
  await expect(card(page)).toContainText("Collections: Household, anna");
  await expect(page.getByTestId("sub-vault-needs")).toContainText("could be several services (spotify, deezer)");
  await expect(page.getByTestId("sub-vault-needs")).toContainText("Several collections are called anna");
  await card(page).getByRole("button", { name: "Disconnect" }).click();
  await expect.poll(() => m.sent.at(-1)).toEqual({ method: "PUT", path: "/api/subscriptions/vault", body: { connected: false } });
});

test("not connected is said as such, whatever state the server keeps by default", async ({ page }) => {
  await mock(page, "admin", all(), mine(), { vault: status({ connected: false, state: "pending" }) });
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-vault-state")).toHaveText("Not connected");
  await expect(page.getByTestId("sub-vault-steps")).toBeVisible();
});

test("without the route (404) there is no card; the page stays", async ({ page }) => {
  await mock(page, "admin", all());
  await page.route("**/api/subscriptions/vault", (r) => r.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-steps")).toBeVisible();
  await expect(card(page)).toHaveCount(0);
});

test("an entry kept in Vaultwarden stands next to the one in OpenBao, without buttons", async ({ page }) => {
  const list = all();
  list.services = list.services.map((s) => (s.id === "spotify" ? { ...s, holders: [{ holder: "household", found_in: "vault-household", filled: { username: true, password: true }, changed_at: new Date().toISOString(), mine: false }, ...s.holders] } : s));
  await mock(page, "admin", list);
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-tile-spotify")).toContainText("Household, anna"); // a holder named once
  await page.getByTestId("sub-tile-spotify").click();
  const vault = panel(page).getByTestId("sub-holder-household-vault");
  await expect(vault).toContainText("Vaultwarden · household");
  await expect(vault).toContainText("Kept in Vaultwarden; it is changed there.");
  await expect(vault.getByRole("button")).toHaveCount(0);
  await expect(panel(page).getByTestId("sub-holder-household").getByRole("button", { name: "Change" })).toBeVisible();
});

test("after a change an operator sees the jobs that follow, each a link, and says which wait", async ({ page }) => {
  const m = await mock(page, "admin", all(), mine(), { jobs: ["job-follow-1", "job-follow-2"] });
  await page.goto("/#/subscriptions");
  await page.getByTestId("sub-tile-spotify").click();
  await panel(page).getByTestId("sub-holder-household").getByRole("button", { name: "Change" }).click();
  await panel(page).getByLabel("Password", { exact: true }).fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  const line = panel(page).getByTestId("sub-jobs");
  await expect(line).toContainText("2 applications are being adjusted");
  await expect(line.getByRole("link", { name: "Music Assistant" })).toHaveAttribute("href", "#/jobs/job-follow-1");
  await expect(line.getByRole("link", { name: "media-library" })).toHaveAttribute("href", "#/jobs/job-follow-2");
  await expect(line).toContainText("Some jobs wait for approval; until then those applications keep the value they have.");
  m.jobs = ["job-follow-1"];
  await panel(page).getByTestId("sub-holder-household").getByRole("button", { name: "Remove" }).click();
  await panel(page).getByRole("button", { name: "Remove for good" }).click();
  // Only a waiting job: nothing is being adjusted yet, and the page says so.
  await expect(panel(page).getByTestId("sub-jobs")).toContainText("1 application follows once its job is approved: Music Assistant");
  await expect(panel(page).getByTestId("sub-jobs")).toContainText("Until then they keep the value they have.");
  await expect(panel(page).getByTestId("sub-jobs")).not.toContainText("being adjusted");
  m.jobs = [];
  await panel(page).getByTestId("sub-holder-household").getByRole("button", { name: "Change" }).click();
  await panel(page).getByLabel("Password", { exact: true }).fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  await expect(panel(page).getByRole("button", { name: "Save in OpenBao" })).toHaveCount(0);
  await expect(panel(page).getByTestId("sub-jobs")).toHaveCount(0); // jobs: [] → no line
});

test("a person without the operator role sees how many of their applications follow, and no link", async ({ page }) => {
  const own = mine();
  own.services = own.services.map((s) => (s.id === "audible" ? { ...s, used_by: [{ workload: "audiobookshelf", name: "Audiobookshelf", holder: "person:demo" }] } : s));
  await mock(page, "viewer", viewerView(), own, { jobs: ["job-follow-1"] });
  await page.goto("/#/subscriptions/mine");
  await page.getByTestId("sub-tile-audible").click();
  await panel(page).getByRole("button", { name: "Change" }).click();
  await panel(page).getByLabel("Password", { exact: true }).fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  const line = panel(page).getByTestId("sub-jobs");
  await expect(line).toContainText("1 application follows once an operator or administrator approves the change: Audiobookshelf. Until then they keep the value they have.");
  await expect(line.getByRole("link")).toHaveCount(0);
});

test("Read now reads the password manager and names the jobs it made", async ({ page }) => {
  const list = all();
  list.vault = { connected: true, last_sync: new Date().toISOString() };
  const m = await mock(page, "operator", viewerView(), mine(), { jobs: ["job-follow-1"] });
  await page.route("**/api/subscriptions", (r) => r.fulfill({ json: { ...viewerView(), vault: list.vault } }));
  await page.goto("/#/subscriptions");
  await page.getByRole("button", { name: "Read now" }).click();
  await expect(page.getByTestId("sub-read-now")).toContainText("Read: 2 entries changed.");
  await expect(page.getByTestId("sub-read-now").getByRole("link", { name: "Music Assistant" })).toBeVisible();
  expect(m.sent.map((s) => s.path)).toEqual(["/api/subscriptions/sync"]);
  await expect(card(page)).toHaveCount(0); // the card with the sign-in is for administrators
});

for (const width of [320, 390]) {
  test(`the password manager's card fits ${width} px without sideways scrolling`, async ({ page }) => {
    await mock(page, "admin", all());
    await page.setViewportSize({ width, height: 800 });
    await page.goto("/#/subscriptions");
    await expect(page.getByTestId("sub-vault-steps")).toBeVisible();
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0);
    const box = await card(page).boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(width);
  });
}

test("the page's head is green only after a read that worked; an administrator sees why it is not", async ({ page }) => {
  const read = new Date(Date.now() - 3 * 3600000).toISOString();
  const m = await mock(page, "admin", { ...all(), vault: { connected: true, last_sync: read } }, mine(), { vault: status({ connected: true, state: "unreachable", organisation: "OpsTend", last_sync: read }) });
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-vault")).toHaveText("Vaultwarden connected · Cannot be read");
  await expect(page.getByTestId("sub-vault")).toHaveClass(/warn/);
  m.vault = status({ connected: true, state: "ok", organisation: "OpsTend", last_sync: read });
  await page.reload();
  await expect(page.getByTestId("sub-vault")).toContainText("Vaultwarden connected · last sync");
  await expect(page.getByTestId("sub-vault")).toHaveClass(/ok/);
});

test("without a read yet the head does not say it was read", async ({ page }) => {
  await mock(page, "operator", { ...all(), vault: { connected: true, last_sync: null } });
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-vault")).toHaveText("Vaultwarden connected · not read yet");
  await expect(page.getByTestId("sub-vault")).not.toHaveClass(/ok/);
});

test("a failed read says when the last good one was; unsupported offers no Read now; a warning carries its sign", async ({ page }) => {
  const read = new Date(Date.now() - 6 * 60000).toISOString();
  const m = await mock(page, "admin", { ...all(), vault: { connected: true, last_sync: read } });
  for (const state of ["sign_in_failed", "wrong_role", "unreachable", "unsupported"] as const) {
    m.vault = status({ state, connected: true, organisation: "OpsTend", last_sync: read });
    await page.goto(`/#/subscriptions?s=${state}`);
    await page.reload();
    await expect(card(page)).toContainText("last read 6 minutes ago");
    await expect(page.getByTestId("sub-vault-state")).toHaveClass(/signed/);
    await expect(page.getByTestId("sub-vault-state").locator("svg")).toHaveCount(1);
    await expect(page.getByTestId("sub-vault-state")).toHaveClass(state === "sign_in_failed" || state === "wrong_role" ? /bad/ : /warn/);
    await expect(page.getByTestId("sub-read-now")).toHaveCount(state === "unsupported" ? 0 : 1);
  }
  m.vault = status({ state: "unreachable", connected: true, organisation: "OpsTend", last_sync: null });
  await page.reload();
  await expect(card(page)).not.toContainText("last read");
  await expect(card(page)).not.toContainText(" ago");
  m.vault = status({ state: "ok", connected: true, organisation: "OpsTend", last_sync: read });
  await page.reload();
  await expect(card(page)).toContainText("read 6 minutes ago");
  await expect(card(page)).not.toContainText("last read");
});

test("the head takes the state from the list where the server says it, for every role", async ({ page }) => {
  await mock(page, "operator", { ...all(), vault: { connected: true, state: "wrong_role", last_sync: new Date().toISOString() } });
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-vault")).toHaveText("Vaultwarden connected · Wrong role");
  await expect(page.getByTestId("sub-vault")).toHaveClass(/bad/);
});

test("without the right to see jobs, names are said only when they match the number of jobs", async ({ page }) => {
  const own = mine();
  own.services = own.services.map((s) => (s.id === "audible" ? { ...s, used_by: [
    { workload: "audiobookshelf", name: "Audiobookshelf", holder: "person:demo" },
    { workload: "music-assistant", name: "Music Assistant", holder: "person:demo" },
  ] } : s));
  await mock(page, "viewer", viewerView(), own, { jobs: ["job-follow-1"] });
  await page.goto("/#/subscriptions/mine");
  await page.getByTestId("sub-tile-audible").click();
  await panel(page).getByRole("button", { name: "Change" }).click();
  await panel(page).getByLabel("Password", { exact: true }).fill("made-up-lab-password");
  await panel(page).getByRole("button", { name: "Save in OpenBao" }).click();
  const line = panel(page).getByTestId("sub-jobs");
  await expect(line).toHaveText("1 application follows once an operator or administrator approves the change. Until then they keep the value they have.");
});

test("connected while the organisation lacks something is its own state, in warning colours, in the card and the head", async ({ page }) => {
  const read = new Date(Date.now() - 6 * 60000).toISOString();
  await mock(page, "admin", { ...all(), vault: { connected: true, state: "setup", last_sync: read } }, mine(), {
    vault: status({ connected: true, state: "setup", organisation: "OpsTend", last_sync: read, needs_you: [{ kind: "no_household", collection: "Household", service: null }] }),
  });
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-vault-state")).toHaveText("Something is missing");
  await expect(page.getByTestId("sub-vault-state")).toHaveClass(/warn/);
  await expect(page.getByTestId("sub-vault-state").locator("svg")).toHaveCount(1);
  await expect(card(page)).toContainText("see Needs you below");
  await expect(page.getByTestId("sub-vault-needs")).toContainText("OpsTend sees no collection \"Household\" in the organisation");
  // The heading stands above the list in one line; beside it, it broke inside a word.
  const needs = page.getByTestId("sub-vault-needs");
  const [heading, list] = [await needs.locator("b").boundingBox(), await needs.locator("ul").boundingBox()];
  expect(heading!.y + heading!.height).toBeLessThanOrEqual(list!.y);
  await expect(page.getByTestId("sub-vault-steps")).toHaveCount(0);
  await expect(card(page).getByRole("button", { name: "Disconnect" })).toBeVisible();
  await expect(page.getByTestId("sub-vault")).toHaveText("Vaultwarden connected · Something is missing");
  await expect(page.getByTestId("sub-vault")).toHaveClass(/warn/);
  await expect(page.getByTestId("sub-vault")).not.toHaveClass(/ok/);
});
