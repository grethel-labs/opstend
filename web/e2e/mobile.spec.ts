import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { answer, config } from "./config-fixtures";
import { all } from "./subscriptions-fixtures";
import { PAGES, settled, sticksOut, violations } from "./pages";

const LANGUAGES: { code: string; locale: string }[] = JSON.parse(readFileSync(new URL("../src/languages.json", import.meta.url), "utf8"));

test("phone layout uses the tab bar and has no horizontal scroll", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("navigation", { name: "Quick navigation" })).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await page.getByRole("navigation", { name: "Quick navigation" }).getByRole("button", { name: "More" }).click();
  await page.getByRole("dialog", { name: "All other areas" }).getByRole("link", { name: "Network" }).click();
  await expect(page.getByRole("heading", { name: "Network", exact: true })).toBeVisible();
});

test("the app is installable as a PWA", async ({ page }) => {
  await page.goto("/");
  const manifest = await page.evaluate(async () => (await fetch("/manifest.webmanifest")).json());
  expect(manifest.display).toBe("standalone");
  expect(manifest.icons.length).toBeGreaterThanOrEqual(2);
  const sw = await page.evaluate(async () => (await navigator.serviceWorker.getRegistration())?.active?.scriptURL ?? null);
  expect(sw === null || sw.endsWith("/sw.js")).toBeTruthy();
});

for (const path of PAGES) {
  test(`${path} fits the phone and has no accessibility violations`, async ({ page }) => {
    await settled(page, path);
    const { overflow, out } = await sticksOut(page);
    expect(overflow, `${path} scrolls sideways`).toBeLessThanOrEqual(1);
    expect(out, `${path} has parts outside the screen`).toEqual([]);
    expect(await violations(page), path).toEqual([]);
  });
}

// Other languages: French, Italian and Spanish texts are often longer than English ones.
for (const { code: lang, locale } of LANGUAGES.filter((l) => l.code !== "en")) {
  test.describe(`in ${lang}`, () => {
    test.use({ locale });
    for (const path of PAGES) {
      test(`${path} fits the phone in ${lang}`, async ({ page }) => {
        await settled(page, path);
        expect(await page.evaluate(() => document.documentElement.lang)).toBe(lang);
        const { overflow, out } = await sticksOut(page);
        expect(overflow, `${path} scrolls sideways in ${lang}`).toBeLessThanOrEqual(1);
        expect(out, `${path} has parts outside the screen in ${lang}`).toEqual([]);
      });
    }
  });
}

test.describe("storage locations", () => {
  test.use({ serviceWorkers: "block" });
  test("storage locations become cards on a phone and do not scroll sideways", async ({ page }) => {
    const location = (id: string, name: string) => ({
      id, name, kind: "webdav", target: {}, where: "https://a-very-long-server-name.example.com/remote.php/dav/files/someone/opstend-backups", use: "backup", append_only: false,
      own_repository_key: false, needs_sign_in: false, checked: { ok: true, at: new Date().toISOString(), free_bytes: 5e9, total_bytes: 1e12 }, created_at: "2026-12-01T00:00:00+00:00",
    });
    await page.route("**/api/storage", (route) => route.fulfill({
      json: {
        locations: [location("aa11", "NAS at the first site"), location("bb22", "Second site")],
        rules: { backup_targets: [{ location: "aa11", keep: { daily: 7, weekly: 4, monthly: 6 } }] },
        applications: [{ workload: "w1", name: "Wiki", backup: new Date().toISOString(), copies: { aa11: { state: "copied", at: new Date().toISOString(), error: "" } } }],
      },
    }));
    await settled(page, "/settings?tab=storage");
    await expect(page.getByTestId("location-aa11")).toBeVisible();
    const { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
    expect(await violations(page)).toEqual([]);
  });
});

test.describe("settings and secrets", () => {
  test.use({ serviceWorkers: "block" });
  test("the tab becomes one column on a phone, with a long value and the band, and does not scroll sideways", async ({ page }) => {
    const long = `https://${"a-very-long-host-name.".repeat(5)}example.com/path`;
    const wide = { ...config, blocks: config.blocks.map((b) => ({ ...b, items: b.items.map((i) => i.name === "username" ? { ...i, value: long, label: "A label that is rather long for a phone screen" } : i) })) };
    await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: wide }));
    // With pages the application brings itself there are four tabs; none may be cut off.
    await page.route("**/api/workloads/mqtt-broker/panel", (r) => r.fulfill({ json: { pages: [{ id: "topics", title: "Topics and subscribers", sections: [] }, { id: "clients", title: "Clients", sections: [] }], actions: {} } }));
    await settled(page, "/apps/mqtt-broker?tab=config");
    await page.locator('[name="cfg-log_level"]').selectOption("debug");
    await expect(page.getByTestId("cfg-band")).toBeVisible();
    const tabs = page.locator("nav.tabs");
    await expect(tabs.getByRole("link")).toHaveCount(4);
    expect(await tabs.evaluate((n) => n.scrollWidth <= n.clientWidth + 1)).toBe(true);
    for (const link of await tabs.getByRole("link").all()) expect(await link.evaluate((a) => a.scrollWidth <= a.clientWidth + 1)).toBe(true);
    const { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
    expect(await violations(page)).toEqual([]);
  });
});

test.describe("subscriptions on a phone", () => {
  test.use({ serviceWorkers: "block" });
  test("tiles stack, a long name wraps, the open service fits and nothing scrolls sideways", async ({ page }) => {
    const long = all();
    long.services[0] = { ...long.services[0], name: "A streaming service with a rather long name that has to wrap" };
    await page.route("**/api/subscriptions", (r) => r.fulfill({ json: long }));
    await settled(page, "/subscriptions");
    await expect(page.getByTestId("sub-steps")).toBeVisible();
    let { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
    await page.getByTestId("sub-tile-netflix").click();
    await page.getByRole("dialog").getByRole("button", { name: "Set for the household" }).click();
    ({ overflow, out } = await sticksOut(page));
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
    expect(await violations(page)).toEqual([]);
  });
});

test.describe("applications in Settings → Secrets", () => {
  test.use({ serviceWorkers: "block" });
  test("the rows stack on a phone, a long path ends in … and nothing scrolls sideways", async ({ page }) => {
    const long = { applications: answer.applications.map((a) => ({ ...a, path: `opstend/apps/${a.id}-${"with-a-rather-long-name-".repeat(3)}/` })) };
    await page.route("**/api/secrets/applications", (r) => r.fulfill({ json: long }));
    await settled(page, "/settings?tab=secrets");
    await expect(page.getByTestId("secrets-applications")).toBeVisible();
    const { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
  });
});

test.describe("the password manager's card on a phone", () => {
  test.use({ serviceWorkers: "block" });
  test("the steps and the sign-in form fit, nothing scrolls sideways", async ({ page }) => {
    await page.route("**/api/subscriptions", (r) => r.fulfill({ json: all() }));
    await page.route("**/api/subscriptions/vault", (r) => r.fulfill({ json: { connected: false, state: "wrong_role", organisation: "OpsTend", collections: [], last_sync: null, needs_you: [{ kind: "duplicate_collection", collection: "a-collection-with-a-rather-long-name-that-has-to-wrap", service: null }] } }));
    await settled(page, "/subscriptions");
    await expect(page.getByTestId("sub-vault-card")).toBeVisible();
    const { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
  });
});

test.describe("the installation's choice of entry on a phone", () => {
  test.use({ serviceWorkers: "block" });
  test("the binding of the film database's key fits, nothing scrolls sideways", async ({ page }) => {
    await page.route("**/api/subscriptions", (r) => r.fulfill({ json: all() }));
    await settled(page, "/apps/install/media-library");
    await expect(page.getByTestId("install-bind-tmdb")).toBeVisible();
    const { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
    expect(await violations(page)).toEqual([]);
  });
});

test("the network map starts readable on a phone and zooms with two fingers", async ({ page, browserName }) => {
  test.skip(browserName !== "chromium", "touch events are sent through the Chromium protocol");
  await page.goto("/#/network/topology");
  const canvas = page.locator(".topo .canvas");
  await canvas.locator("svg").waitFor();
  const scale = () => page.locator(".topo .zoomed").evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).a);
  const start = await scale();
  expect(start).toBeGreaterThanOrEqual(1);
  const b = (await canvas.boundingBox())!;
  const cx = b.x + b.width / 2, cy = b.y + b.height / 2;
  const cdp = await page.context().newCDPSession(page);
  const touch = (type: string, pts: { x: number; y: number; id: number }[]) =>
    cdp.send("Input.dispatchTouchEvent", { type, touchPoints: pts });
  const two = (d: number) => [{ x: cx - d, y: cy, id: 1 }, { x: cx + d, y: cy, id: 2 }];
  await touch("touchStart", two(30));
  for (let d = 30; d <= 90; d += 10) await touch("touchMove", two(d));
  await touch("touchEnd", []);
  expect(await scale()).toBeGreaterThan(start * 1.5);
  // One finger moves the map.
  const e0 = await page.locator(".topo .zoomed").evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).e);
  await touch("touchStart", [{ x: cx, y: cy, id: 1 }]);
  for (let i = 1; i <= 6; i++) await touch("touchMove", [{ x: cx + i * 10, y: cy, id: 1 }]);
  await touch("touchEnd", []);
  const e1 = await page.locator(".topo .zoomed").evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).e);
  expect(e1 - e0).toBeGreaterThan(30);
});
