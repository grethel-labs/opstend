import { expect, test, type Page } from "@playwright/test";

// Systems in the new look: a machine is a box with what runs on it.
// What a test puts in the place of an answer must reach the page.
test.use({ serviceWorkers: "block" });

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
  await page.goto("/#/hosts/linux%3Anuc-c");
  const more = page.getByRole("link", { name: "7 more VMs and containers" });
  for (let time = 0; time < 2; time++) {
    await more.focus();
    await page.keyboard.press("Enter");
    await expect(page.locator('[data-el="host/guests"]')).toBeFocused();
    await expect(page).toHaveURL(/#\/hosts\/linux%3Anuc-c$/);
  }
});

test("a save that half failed says so and shows what is in force", async ({ page }) => {
  let saved: string | undefined;
  await page.route("**/api/hosts/linux%3Anuc-c", async (route) => {
    const real = await (await route.fetch()).json() as { update_mode: Record<string, unknown> };
    await route.fulfill({ json: saved ? { ...real, update_mode: { ...real.update_mode, chosen: saved } } : real });
  });
  await page.route("**/api/hosts/*/update-mode", (route) => {
    saved = (route.request().postDataJSON() as { updates: string }).updates;
    return route.fulfill({ json: {} });
  });
  await page.route("**/api/network/modules/router", (route) => route.fulfill({ status: 500, json: { detail: "The router could not be set." } }));
  await page.goto("/#/hosts/linux%3Anuc-c");
  await page.locator('select[name="update-mode"]').selectOption("manual");
  await page.getByRole("checkbox", { name: "This machine routes between networks" }).click();
  const band = page.getByRole("region", { name: "Unsaved changes" });
  await band.getByRole("button", { name: "Save" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("dialog").getByRole("alert")).toContainText("The router could not be set.");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.locator('select[name="update-mode"]')).toHaveValue("manual");
  await expect(band).toContainText("1 change, not saved");
  await expect(band).toContainText("routes between networks");
  await expect(band).not.toContainText("maintenance window");
});

for (const rule of ["update rule", "router"] as const) {
  test(`the ${rule} of a host is a draft until a person confirms it`, async ({ page }) => {
    const sent: string[] = [];
    await page.route(/\/api\/(hosts\/[^/]+\/update-mode|network\/modules\/router)$/, (route) => {
      sent.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
      return route.fulfill({ json: {} });
    });
    await page.goto("/#/hosts/linux%3Anuc-c");
    if (rule === "router") await page.getByRole("checkbox", { name: "This machine routes between networks" }).click();
    else await page.locator('select[name="update-mode"]').selectOption("manual");
    const band = page.getByRole("region", { name: "Unsaved changes" });
    await expect(band).toBeVisible();
    await band.getByRole("button", { name: "Save" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    expect(sent).toEqual([]);
    await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toContain(rule === "router" ? "PUT /api/network/modules/router" : "/update-mode");
  });
}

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
