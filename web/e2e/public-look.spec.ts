import { expect, test, type Page } from "@playwright/test";

// Public access in the new look: the way of a request is drawn, every part is an element,
// and nothing that could be chosen before is lost.
// What a test puts in the place of an answer must reach the page.
test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

type Entry = { id: string; kind: string; name: string; actions: { name: string; effect: string }[] };
const index = async (page: Page) => {
  await page.evaluate(() => window.page!.ready());
  return page.evaluate(() => window.page!.index()) as Promise<Entry[]>;
};
const sideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const open = async (page: Page) => {
  await page.goto("/#/settings?tab=entry");
  await page.getByTestId("entry-status.workshop.example").waitFor();
};

test("the way of a request from outside to the application is drawn", async ({ page }) => {
  await open(page);
  const way = page.getByTestId("entry-status.workshop.example").getByRole("group", { name: /^Way of a request/ });
  await expect(way).toHaveAccessibleName(/status\.workshop\.example.*Uptime Kuma/);
  for (const part of ["Internet", "open to everyone", "Uptime Kuma"]) await expect(way).toContainText(part);
  await way.getByRole("link", { name: "Uptime Kuma" }).click();
  await expect(page).toHaveURL(/#\/apps\/kuma$/);
});

test("what is published stands before the form for another entry, and nothing is said twice", async ({ page }) => {
  await open(page);
  const headings = await page.locator("main section h2").allTextContents();
  expect(headings.indexOf("Public entries")).toBeLessThan(headings.indexOf("Run a second entry"));
  const entry = page.getByTestId("entry-status.workshop.example");
  await expect(entry.getByText(/^Certificate valid until/)).toHaveCount(1);
});

test("public access has one id for each part, and its changes end as jobs", async ({ page }) => {
  await open(page);
  const found = await index(page);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  const entry = found.filter((e) => e.id.startsWith("public/entries/"));
  const named = entry.flatMap((e) => e.actions.map((a) => `${e.name}:${a.effect}`));
  for (const action of ["Withdraw:change", "Remove:change", "Access:look", "Paths:look"]) expect(named).toContain(action);
});

test("a TCP port is prepared only after it was opened to everyone on purpose", async ({ page }) => {
  await open(page);
  await page.getByTestId("publish").click();
  const form = page.getByTestId("publish-form");
  await form.locator('select[name="publish-kind"]').selectOption("guest");
  await form.locator('select[name="publish-target"]').selectOption("pve:home:104");
  await form.getByText("TCP port, forwarded as it is").click();
  await form.locator('input[name="publish-target-port"]').fill("25565");
  await form.locator('input[name="publish-hostname"]').fill("game.workshop.example");
  await expect(form.getByRole("button", { name: "Prepare" })).toBeDisabled();
  await form.locator('input[name="publish-open"]').check();
  await expect(form.getByRole("button", { name: "Prepare" })).toBeEnabled();
});

test("groups the sign-in service knows are ticked, others are typed", async ({ page }) => {
  await page.route("**/api/publications/sign-in-groups", (route) => route.fulfill({ json: { provider: "Users and sign-in", listed: true, groups: ["family", "ops"] } }));
  let sent: Record<string, unknown> | null = null;
  await page.route("**/api/publications/*/sign-in", (route) => { sent = route.request().postDataJSON(); return route.fulfill({ status: 409, json: { detail: "not now" } }); });
  await open(page);
  const entry = page.getByTestId("entry-status.workshop.example");
  await entry.getByRole("button", { name: "Sign-in" }).click();
  const form = entry.getByTestId("change-sign-in");
  await form.getByText("Yes, people sign in at").click();
  await form.getByRole("checkbox", { name: "family" }).check();
  const typed = form.getByLabel("Only these groups (optional)");
  await expect(typed).toHaveValue("family");
  await typed.fill("family, guests");
  await form.getByRole("button", { name: "Prepare" }).click();
  await expect.poll(() => sent).toEqual({ mode: "required", groups: ["family", "guests"] });
  await expect(page.getByRole("dialog")).toContainText("not now");
});

test("on a phone nothing scrolls sideways, in the page and in the form", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await open(page);
  expect(await sideways(page)).toBeLessThanOrEqual(0);
  await page.getByTestId("publish").click();
  const form = page.getByTestId("publish-form");
  await form.waitFor();
  expect(await form.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
});

test("the emergency path is built from elements; approving and switching are for a person", async ({ page }) => {
  await page.route("**/api/workloads/kuma/emergency", (route) => route.fulfill({ json: {
    applies: true, on: true, supported: true, reason: "", active: true, since: "2026-12-01T00:00:00+00:00", count: 3, to: [],
    apps: [{ id: "notes", name: "Notes", grants: [{ alias: "local:high", chain: ["cloud/a"], secrets: "refuse", ask_first: true }] }],
    providers: [{ name: "cloud", class: "cloud", ready: true, models: ["cloud/a"] }],
    waiting: [{ app: "notes", name: "Notes", alias: "local:high" }], last_recovery_minutes: null,
  } }));
  await page.goto("/#/apps/kuma");
  const card = page.getByTestId("emergency");
  await card.waitFor();
  const found = (await index(page)).filter((e) => e.id.startsWith("public/emergency/"));
  const named = found.flatMap((e) => e.actions.map((a) => `${e.name}:${a.effect}`));
  for (const action of ["Approve for this outage:change", "Take away:change", "Create preview:change", "Switch off every emergency path:change"]) expect(named).toContain(action);
  for (const id of ["approve", "switch"]) {
    const element = found.find((e) => e.id.includes(`/${id}`))!;
    const result = await page.evaluate((e) => window.page!.invoke(e, "press"), element.id);
    expect(result).toMatchObject({ ok: false });
  }
});

const texts = async (page: Page, under: string) => {
  await page.evaluate(() => window.page!.ready());
  return page.evaluate((under) => window.page!.index().filter((e) => e.kind === "text" && e.id.startsWith(under)).map((e) => ({ id: e.id, value: e.value ?? "" })), under);
};
const said = async (page: Page, under: string) => (await texts(page, under)).map((e) => e.value).join(" | ");
type Row = Record<string, unknown> & { hostname: string; status: Record<string, unknown> };
const publications = (page: Page, change: (row: Row) => void) => page.route("**/api/publications", async (route) => {
  if (route.request().method() !== "GET") return route.fallback();
  const rows = await (await route.fetch()).json() as Row[];
  rows.filter((r) => r.hostname === "status.workshop.example").forEach(change);
  await route.fulfill({ json: rows });
});

test("what is wrong with a published name can be read from the page", async ({ page }) => {
  await publications(page, (row) => {
    Object.assign(row, { upstream_https: true, upstream_trust: null, undecided_paths: [{ path: "/admin", label: "Admin page" }] });
    row.status.error = "the target closed the connection";
  });
  await open(page);
  const read = await said(page, "public/entries/");
  for (const part of ["/admin (Admin page)", "nobody has decided yet. Choose under Target", "the target closed the connection"]) expect(read).toContain(part);
});

test("what the check of a name found can be read, passed or not, and why it could not check", async ({ page }) => {
  let fail = false;
  await page.route("**/api/publications/preflight", (route) => fail
    ? route.fulfill({ status: 500, json: { detail: "the resolver did not answer" } })
    : route.fulfill({ json: { checks: [{ id: "name", ok: true, text: "A valid name.", todo: "", blocking: true }, { id: "dns", ok: false, text: "It leads nowhere.", todo: "Create a record.", blocking: false }] } }));
  await open(page);
  await page.getByTestId("publish").click();
  const form = page.getByTestId("publish-form");
  await form.locator('input[name="publish-hostname"]').fill("a.workshop.example");
  await form.getByRole("button", { name: "Check the name" }).click();
  await form.getByTestId("publish-preflight").waitFor();
  const read = await said(page, "public/publish/");
  for (const part of ["A valid name. passed", "It leads nowhere. check Create a record."]) expect(read).toContain(part);
  fail = true;
  await form.getByRole("button", { name: "Check the name" }).click();
  await expect(form.getByRole("alert")).toBeVisible();
  expect(await said(page, "public/publish/")).toContain("the resolver did not answer");
});

test("what the settings and the emergency path warn about can be read", async ({ page }) => {
  await page.route("**/api/public-entry", async (route) => route.fulfill({ json: { ...await (await route.fetch()).json(), stale: true } }));
  await page.route("**/api/workloads/kuma/emergency", (route) => route.fulfill({ json: {
    applies: true, on: false, supported: false, reason: "This gateway is too old for it.", active: true, since: "2026-12-01T00:00:00+00:00", count: 3, to: [],
    apps: [], providers: [], waiting: [], last_recovery_minutes: null,
  } }));
  await open(page);
  expect(await said(page, "public/setting/")).toContain("does not serve what is stored yet");
  await page.goto("/#/apps/kuma");
  await page.getByTestId("emergency").waitFor();
  const read = await said(page, "public/emergency/");
  for (const part of ["This gateway is too old for it.", "Switched off for every application.", "3 requests answered by a provider"]) expect(read).toContain(part);
});

test("a rule for a path, stored or wanted by the adapter, is found and worked by its id", async ({ page }) => {
  await publications(page, (row) => Object.assign(row, { paths: [{ path: "/admin/x", mode: "open" }], undecided_paths: [{ path: "/setup", label: "Setup page" }] }));
  await open(page);
  await page.getByTestId("entry-status.workshop.example").getByRole("button", { name: "Paths" }).click();
  await page.getByTestId("change-paths").waitFor();
  const found = await index(page);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  const rules = found.filter((e) => e.kind === "choice" && e.id.includes("/change-paths/mode/"));
  expect(rules.map((e) => e.name).sort()).toEqual(["What happens at /admin/x", "What happens at /setup"]);
  // Every id is a path of short names: a path of a rule is one name in it, not several.
  for (const e of found) expect(e.id).not.toMatch(/\/\/|\/admin\/x/);
  const stored = rules.find((e) => e.name.endsWith("/admin/x"))!;
  expect(await page.evaluate((id) => window.page!.invoke(id, "select", "blocked"), stored.id)).toMatchObject({ ok: true });
  await expect(page.getByLabel("What happens at /admin/x")).toHaveValue("blocked");
});

test("who may open a name is asked under the same field names as before", async ({ page }) => {
  await open(page);
  const entry = page.getByTestId("entry-push.workshop.example");
  await entry.getByRole("button", { name: "Access" }).click();
  await expect(entry.locator('input[name^="access-"][name$="-mode"]')).toHaveCount(2);
});

test("the arrows of the way are seen in every entry, the last one too", async ({ page }) => {
  await open(page);
  for (const name of ["entry-push.workshop.example", "entry-status.workshop.example"]) {
    const entry = page.getByTestId(name);
    await entry.scrollIntoViewIfNeeded();
    const arrows = entry.locator(".flow-right[data-drawn] path");
    await expect(arrows.first()).toBeAttached();
    for (const stroke of await arrows.evaluateAll((all) => all.map((path) => getComputedStyle(path).stroke))) expect(stroke, name).not.toBe("rgba(0, 0, 0, 0)");
  }
});

test("Zorec may check a name, which only reads, and then reads what was found", async ({ page }) => {
  await open(page);
  await page.getByTestId("publish").click();
  await page.locator('input[name="publish-hostname"]').fill("a.workshop.example");
  const button = (await index(page)).find((e) => e.id === "public/publish/check")!;
  expect(button.actions.map((a) => a.effect)).toEqual(["look"]);
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET") sent.push(`${r.method()} ${new URL(r.url()).pathname}`); });
  expect(await page.evaluate((id) => window.page!.invoke(id, "press"), button.id)).toMatchObject({ ok: true });
  await expect(page.getByTestId("publish-preflight")).toBeVisible();
  expect(sent).toEqual(["POST /api/publications/preflight"]);
  expect(await said(page, "public/publish/")).toContain("passed");
});

test("a target the entry cannot connect to is said, on a phone as well", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const said = "The entry's host cannot reach the target at 10.0.0.9:3001: the connection timed out.";
  await page.route("**/api/publications", async (route) => {
    const rows = await (await route.fetch()).json();
    for (const row of rows) {
      if (row.hostname !== "status.workshop.example") continue;
      row.status = { ...row.status, checked_at: new Date().toISOString(), serving: true, target_reached: false, target_unreached: "timeout", error: said };
    }
    await route.fulfill({ json: rows });
  });
  await open(page);
  const entry = page.getByTestId("entry-status.workshop.example");
  await expect(entry.getByText("target cannot be reached", { exact: true })).toBeVisible();
  await expect(entry.getByRole("group", { name: /^Way of a request/ })).toContainText("cannot be reached");
  await expect(entry).toContainText(said);
  expect(await sideways(page)).toBeLessThanOrEqual(0);
});

test("the form to publish appears whole: what comes late does not move its buttons", async ({ page }) => {
  // #882: the answer about the sign-in service came after the form and pushed "Prepare"
  // down, so a click that was on its way hit nothing.
  let answer: () => void = () => {};
  const late = new Promise<void>((done) => { answer = done; });
  await page.route("**/api/publications/sign-in-groups", async (route) => {
    await late;
    await route.fulfill({ json: { provider: "", listed: false, groups: [] } });
  });
  await open(page);
  const targets = page.waitForResponse("**/api/publications/targets");
  await page.getByTestId("publish").click();
  await targets;
  await expect(page.getByRole("dialog")).toContainText("Loading");
  await expect(page.getByTestId("publish-form")).toHaveCount(0);
  answer();
  await expect(page.getByTestId("publish-form")).toContainText("no sign-in service runs");
});

test("a page that only offers to publish does not ask for the sign-in service yet", async ({ page }) => {
  let asked = 0;
  await page.route("**/api/publications/sign-in-groups", (route) => { asked += 1; return route.fallback(); });
  await page.goto("/#/apps/kuma");
  await page.getByTestId("add-entry").waitFor();
  await page.waitForLoadState("networkidle");
  expect(asked).toBe(0);
  await page.getByTestId("add-entry").click();
  await expect.poll(() => asked).toBeGreaterThan(0);
});
