import { expect, test, type Page } from "@playwright/test";

// Public access in the new look: the way of a request is drawn, every part is an element,
// and nothing that could be chosen before is lost.
// What a test puts in the place of an answer must reach the page.
test.use({ serviceWorkers: "block" });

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
