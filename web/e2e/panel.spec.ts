import { expect, test, type Page } from "@playwright/test";
import { violations } from "./pages";

// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

// The demo's push service (ntfy) brings its own pages (panel v1): what they show comes
// from its read commands, and what they change is a job with the service's own preview.

test("an application's own pages show facts and a table, and a row action previews what the service will do", async ({ page }) => {
  await page.goto("/#/apps/push");
  await page.getByRole("navigation").getByRole("link", { name: "Topics" }).click();
  const topics = page.getByTestId("panel-page-topics");
  await expect(topics.getByText("Messages today")).toBeVisible();
  await expect(topics.getByText("48", { exact: true })).toBeVisible();
  await expect(topics.getByText("50.0 MiB")).toBeVisible();
  const garden = topics.getByRole("row", { name: /garden/ });
  await expect(garden.getByRole("cell", { name: "No", exact: true })).toBeVisible();
  await garden.getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("dialog")).toContainText("Only clients with a token can read garden afterwards.");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps/push?tab=topics");
  await expect(page.getByTestId("panel-page-topics").getByRole("row", { name: /garden/ }).getByRole("cell", { name: "Yes", exact: true })).toBeVisible();
});

test("a value the service makes for one look is shown once", async ({ page }) => {
  await page.goto("/#/apps/push?tab=topics");
  await page.getByTestId("panel-page-topics").getByRole("button", { name: "Add a topic" }).click();
  const ask = page.getByRole("dialog");
  await ask.getByLabel("Topic").fill("doors");
  await ask.getByRole("button", { name: "Create preview" }).click();
  await expect(page.getByRole("dialog")).toContainText("Add the topic doors.");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  const result = page.getByTestId("panel-result");
  await result.getByRole("button", { name: "Show once" }).click({ timeout: 20_000 });
  await expect(page.getByTestId("panel-secret").getByTestId("copy-value")).toHaveText(/^tk_/);
  await page.reload();
  await page.getByTestId("panel-result").getByRole("button", { name: "Show once" }).click();
  await expect(page.getByTestId("panel-result")).toContainText("shown already");
});

test("system services lead to the pages their applications bring", async ({ page }) => {
  await page.goto("/#/apps?tab=system");
  await page.getByTestId("slot-page-push-settings").click();
  const settings = page.getByTestId("panel-page-settings");
  await expect(settings.getByLabel("Largest attachment (MB)")).toHaveValue("15");
  await expect(settings.getByRole("link", { name: "Open ntfy" })).toHaveAttribute("href", "https://push.workshop.example/");
});

// Every part of a panel page is an element (docs/design-element-system.md): it has an id
// made of the page, the section and the row, and everything that does something has a name.

declare const page: NonNullable<Window["page"]>; // in the browser

/** The index once the page stands still and its data is drawn. */
async function index(tab: Page) {
  await expect(async () => tab.evaluate(() => page.ready())).toPass();
  return tab.evaluate(() => page.index());
}

for (const [path, ids] of [
  ["/#/apps/push?tab=topics", ["panel/topics/1/messages_today", "panel/topics/2", "panel/topics/2/garden", "panel/topics/2/garden/topic-close", "panel/topics/3/topic-add"]],
  ["/#/apps/push?tab=settings", ["panel/settings/1", "panel/settings/1/fields/cache", "panel/settings/1/fields/visitor_limit", "panel/settings/1/save", "panel/settings/2/open"]],
] as const) {
  test(`every part of ${path} is in the index, once, and every control has a name`, async ({ page: tab }) => {
    await tab.goto(path);
    await expect(tab.getByTestId("loading")).toHaveCount(0);
    await expect(tab.locator(`[data-el="${ids[0]}"]`)).toBeVisible();
    const all = await index(tab);
    for (const id of ids) expect(all.find((e) => e.id === id), id).toBeTruthy();
    expect(all.filter((e) => e.actions.length && !e.name)).toEqual([]);
    expect(await tab.evaluate(() => page.twice())).toEqual([]);
  });
}

test("the fields of an action are elements, and typing stays a draft", async ({ page: tab }) => {
  await tab.goto("/#/apps/push?tab=topics");
  await tab.getByTestId("panel-page-topics").getByRole("button", { name: "Add a topic" }).click();
  await index(tab);
  const changed: string[] = [];
  tab.on("request", (r) => { if (r.method() !== "GET") changed.push(r.url()); });
  expect(await tab.evaluate(() => page.invoke("panel-ask/topics/fields/topic", "set", "doors"))).toEqual({ ok: true });
  await expect(tab.getByRole("dialog").getByLabel("Topic")).toHaveValue("doors");
  expect(changed).toEqual([]);
});

/** The demo's panel with something changed, as another service could send it. */
async function panelOf(tab: Page, change: (panel: any) => void) {
  await tab.route("**/api/workloads/push/panel", async (route) => {
    const response = await route.fetch();
    const panel = await response.json();
    change(panel);
    await route.fulfill({ response, json: panel });
  });
}

test("on a phone the buttons of a row stand without a heading over them", async ({ page: tab }) => {
  await tab.setViewportSize({ width: 390, height: 844 });
  await tab.goto("/#/apps/push?tab=topics");
  const last = tab.locator('[data-el="panel/topics/2/garden"] td').last();
  await expect(last.getByRole("button", { name: "Close" })).toBeVisible();
  expect(await last.evaluate((td) => getComputedStyle(td, "::before").content)).toBe("none");
});

test.describe("what a service can send besides", () => {
  test.use({ serviceWorkers: "block" });

  test("a table drawn as a flow and as a timeline says the same in a sentence and keeps its rows", async ({ page: tab }) => {
    await panelOf(tab, (panel) => {
      const table = panel.pages[0].sections[1];
      panel.pages[0].sections.splice(1, 1,
        { ...table, id: "way", title: "Way", draw: "flow", name: "topic", by: "subscribers" },
        { ...table, id: "past", title: "Past", row_actions: [], draw: "timeline", name: "topic", when: "last" });
    });
    await tab.goto("/#/apps/push?tab=topics");
    const way = tab.locator('[data-el="panel-box/topics/way"]');
    await expect(way.getByRole("img", { name: "Way: alerts, backups, garden" })).toBeVisible();
    await expect(way.getByRole("row", { name: /garden/ })).toBeVisible();
    await expect(tab.getByRole("img", { name: "Past: alerts, backups, garden" })).toBeVisible();
    await index(tab);
    expect(await tab.evaluate(() => page.twice())).toEqual([]);
    expect(await violations(tab)).toEqual([]);
    await tab.setViewportSize({ width: 390, height: 844 });
    expect(await tab.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  });

  test("of a long table the index holds 50 rows and counts the rest", async ({ page: tab }) => {
    await tab.route("**/api/workloads/push/panel/data/topics", (route) =>
      route.fulfill({ json: { data: Array.from({ length: 800 }, (_, i) => ({ topic: `t${i}`, subscribers: i, closed: true, last: null })) } }));
    await tab.goto("/#/apps/push?tab=topics");
    await expect(tab.locator('[data-el="panel/topics/2/t799"]')).toBeAttached({ timeout: 20_000 });
    const all = await index(tab);
    expect(all.find((e) => e.id === "panel/topics/2")!.more).toBe(750);
    expect(all.filter((e) => e.kind === "row" && e.parent === "panel/topics/2")).toHaveLength(50);
  });

  test("a slash in a row's key does not make it the button of another row", async ({ page: tab }) => {
    await tab.route("**/api/workloads/push/panel/data/topics", (route) =>
      route.fulfill({ json: { data: [{ topic: "a", closed: true }, { topic: "a/topic-close", closed: false }] } }));
    await tab.goto("/#/apps/push?tab=topics");
    await expect(tab.locator('[data-el="panel/topics/2/a%2Ftopic-close"]')).toBeAttached();
    await expect(tab.locator('[data-el="panel/topics/2/a/topic-close"]')).toHaveRole("button");
    expect(await tab.evaluate(() => page.twice())).toEqual([]);
  });

  test("two rows of one name get two elements", async ({ page: tab }) => {
    await tab.route("**/api/workloads/push/panel/data/topics", (route) =>
      route.fulfill({ json: { data: [{ topic: "a", closed: true }, { topic: "a", closed: false }] } }));
    await tab.goto("/#/apps/push?tab=topics");
    await expect(tab.locator('[data-el="panel/topics/2/a#2"]')).toBeAttached();
    expect(await tab.evaluate(() => page.twice())).toEqual([]);
  });

  test("a secret field keeps its value out of the index, and a list is typed line by line", async ({ page: tab }) => {
    await panelOf(tab, (panel) => {
      panel.actions["topic-add"].input.properties = {
        password: { type: "string", title: "Password", format: "password" },
        hosts: { type: "array", title: "Hosts", items: { type: "string" } },
      };
      panel.actions["topic-add"].input.required = [];
    });
    await tab.goto("/#/apps/push?tab=topics");
    await tab.getByTestId("panel-page-topics").getByRole("button", { name: "Add a topic" }).click();
    const dialog = tab.getByRole("dialog");
    await dialog.getByLabel("Password").fill("not-for-the-index");
    await dialog.getByLabel("Hosts").pressSequentially("one\ntwo");
    await expect(dialog.getByLabel("Hosts")).toHaveValue("one\ntwo");
    const all = await index(tab);
    expect(all.find((e) => e.id === "panel-ask/topics/fields/password")!.kind).toBe("password");
    expect(JSON.stringify(all)).not.toContain("not-for-the-index");
  });
});
