// The server's guidance names elements of the pages by their ids
// (src/opstend/zorec/page_targets.json). Each of them is on its page, for every application of
// the catalog, so that the server and the pages do not drift apart.
import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import type { Adapter } from "../src/shop/workload";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const targets = JSON.parse(readFileSync(new URL("../../src/opstend/zorec/page_targets.json", import.meta.url), "utf8")) as Record<string, string>;
const APP = "mqtt-broker";
const id = (key: string, name = "") => targets[key].replace("{app}", APP).replace("{name}", name);
const element = (page: Page, at: string) => page.locator(`#main [data-el="${at}"]`);

test("every target of the server's guidance is checked here", () => {
  expect(Object.keys(targets).sort()).toEqual(["application.backups", "application.jobs", "application.setting", "application.settings", "identity.import", "subscriptions.new_service", "subscriptions.password_manager", "subscriptions.search", "subscriptions.service"]);
});

test("the parts of an application and the identity import are elements", async ({ page }) => {
  await settled(page, `/apps/${APP}`);
  for (const key of ["application.settings", "application.backups", "application.jobs"]) await expect(element(page, id(key))).toBeAttached();
  await settled(page, "/settings?tab=users");
  await expect(element(page, id("identity.import"))).toBeAttached();
});

test("the places of the page Subscriptions are elements", async ({ page }) => {
  await settled(page, "/subscriptions");
  for (const key of ["subscriptions.new_service", "subscriptions.password_manager"]) await expect(element(page, id(key))).toBeAttached();
  await expect(element(page, id("subscriptions.service", "tmdb"))).toBeAttached();
  await settled(page, "/subscriptions/mine");
  // A service without an entry is behind "Show more": Zorec searches for it first.
  await element(page, id("subscriptions.search")).locator("input").fill("tmdb");
  await expect(element(page, id("subscriptions.service", "tmdb"))).toBeAttached();
});

test("every setting a person may change has its id, for every application of the catalog", async ({ page }) => {
  test.slow();
  await settled(page, "/jobs");
  const catalog = (await (await page.request.get("/api/catalog")).json()) as Adapter[];
  let shown: Adapter | undefined;
  await page.route(`**/api/workloads/${APP}`, async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    await route.fulfill({ response: res, json: shown ? { ...body, adapter: shown } : body });
  });
  // As AppSettings chooses them: not made from others, not a secret OpsTend makes, not the model of an engine.
  const editable = (a: Adapter) => a.settings.filter((s) => !s.template && !(s.type === "secret" && s.generate) && !((a.provides ?? []).includes("ai-engine") && s.name === "model"));
  const withSettings = catalog.filter((a) => editable(a).length > 0);
  expect(withSettings.length).toBeGreaterThan(5);
  for (const adapter of withSettings) {
    shown = adapter;
    await page.goto("/#/jobs");
    // A change of the hash loads no new document, so `settled` cannot wait for its data.
    const answered = page.waitForResponse(`**/api/workloads/${APP}`);
    await settled(page, `/apps/${APP}`);
    await answered;
    for (const s of editable(adapter)) await expect(element(page, id("application.setting", s.name)), `${adapter.id}: ${s.name}`).toBeAttached();
  }
});
