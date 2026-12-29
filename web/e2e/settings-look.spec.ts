import { expect, test, type Page } from "@playwright/test";
import { approveChange, settled, sticksOut } from "./pages";

// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

// The settings pages drawn from the server's description of them (design-element-system.md,
// section 9): the list and the pages are compared in both directions, and what a person reads
// about a change stands where they changed it, also on a phone. Nothing here is approved.
declare const page: NonNullable<Window["page"]>; // in the browser

// The groups these pages draw. Those still to move get shorter with every part until it is
// empty; the others belong to the pages of other parts of the look work.
const NOT_MOVED_YET: string[] = [];
const OTHER_PAGES: [string, string][] = [
  ["updates/", "D9"], ["apps/", "D9"], ["catalog/", "D9"], ["security/service/", "D9"], ["directory/", "D9"],
  ["hosts/", "D10"], ["cluster/controllers/", "D10"],
  ["entry/", "D11"],
];
const starts = (id: string, prefixes: string[]) => prefixes.some((p) => id.startsWith(p));
const elsewhere = (id: string) => starts(id, OTHER_PAGES.map(([p]) => p));

/** The list, with the session the demo gives whoever opens it. */
const listed = async (tab: Page): Promise<{ id: string; page: string; limits: { items?: string } }[]> => {
  await tab.request.get("/api/session");
  return (await tab.request.get("/api/settings/index")).json();
};
const settingElements = (tab: Page) => tab.evaluate(async () => {
  await page.ready();
  return page.index().filter((e) => e.kind === "setting" || e.kind === "secret").map((e) => e.id);
});
const set = (tab: Page, id: string, value: unknown) => tab.evaluate(async ([i, v]) => { await page.ready(); return page.invoke(i as string, "set", v); }, [id, value]);
const select = (tab: Page, id: string, value: unknown) => tab.evaluate(async ([i, v]) => { await page.ready(); return page.invoke(i as string, "select", v); }, [id, value]);

test("every setting of these pages is an element on them, and every such element is in the list", async ({ page: tab }) => {
  const all = (await listed(tab)).map((e) => e.id);
  const seen = new Set<string>();
  await settled(tab, "/settings?tab=automation");
  for (const id of await settingElements(tab)) seen.add(id);
  await settled(tab, "/settings?tab=storage");
  for (const id of await settingElements(tab)) seen.add(id);
  await settled(tab, "/settings?tab=notifications");
  // The page shows what belongs to the chosen way: each way is tried as a draft.
  expect(await set(tab, "notifications/approve/links", true)).toEqual({ ok: true });
  for (const way of ["ntfy", "webhook", "email"]) {
    expect(await set(tab, "notifications/way", way)).toEqual({ ok: true });
    for (const id of await settingElements(tab)) seen.add(id);
  }
  // Dropped by hand: leaving with drafts would ask first.
  expect(await tab.evaluate(() => page.invoke("notifications/band/discard", "press"))).toEqual({ ok: true });
  await settled(tab, "/settings?tab=api");
  for (const id of await settingElements(tab)) seen.add(id);
  await settled(tab, "/settings?tab=secrets");
  for (const id of await settingElements(tab)) seen.add(id);
  await settled(tab, "/settings?tab=recovery");
  for (const id of await settingElements(tab)) seen.add(id);
  await settled(tab, "/subscriptions");
  for (const id of await settingElements(tab)) seen.add(id);
  await settled(tab, "/settings?tab=ai");
  // A source's key stands in the source once it is opened.
  for (const id of await tab.evaluate(async () => { await page.ready(); return page.index().map((e) => e.id).filter((i) => /^ai\/providers\/[^/]+\/edit$/.test(i)); }))
    expect(await tab.evaluate((i) => page.invoke(i, "press"), id)).toEqual({ ok: true });
  for (const id of await settingElements(tab)) seen.add(id);
  // A setting that holds several things of one kind, such as the model sources, is a list.
  const objects = (await listed(tab)).filter((e) => e.limits.items === "object").map((e) => e.id);
  for (const id of await tab.evaluate(async (ids) => { await page.ready(); return ids.filter((i) => page.find(i)?.kind === "list"); }, objects)) seen.add(id);
  expect([...seen].filter((id) => !all.includes(id))).toEqual([]);
  expect(all.filter((id) => !seen.has(id) && !elsewhere(id) && !starts(id, NOT_MOVED_YET))).toEqual([]);
  // Once a page draws one that is listed as waiting, it comes off the list.
  expect([...seen].filter((id) => starts(id, NOT_MOVED_YET) || elsewhere(id))).toEqual([]);
});

// `ready()` answers for the settings of a page too, also for a part that draws nothing until
// they are there. Once failed: a slow answer, and the setting was not in the index yet.
test.describe("the list of settings, slow or not readable", () => {
  // Through the service worker a route would not see the request.
  test.use({ serviceWorkers: "block" });

  test("a page is not ready before its settings are there", async ({ page: tab }) => {
    await settled(tab, "/settings?tab=api");
    let asked = 0;
    await tab.route("**/api/settings/index", async (route) => {
      asked++;
      await new Promise((resolve) => setTimeout(resolve, 1000));
      await route.fallback();
    });
    await tab.goto("/#/settings?tab=storage");
    expect(await settingElements(tab)).toContain("storage/old-copy-days");
    expect(asked).toBeGreaterThan(0);
  });

  test("a page that is not ready in time says what it waited for", async ({ page: tab }) => {
    await settled(tab, "/settings?tab=api");
    await tab.route("**/api/settings/index", async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 5000));
      await route.fallback();
    });
    await tab.goto("/#/settings?tab=storage");
    await expect(settingElements(tab)).rejects.toThrow(/still hold the page.*at #\/settings\?tab=storage/);
  });

  test("a page becomes ready when its settings cannot be read", async ({ page: tab }) => {
    await settled(tab, "/settings?tab=api");
    await tab.route("**/api/settings/index", (route) => route.fulfill({ status: 500, json: { detail: "no list" } }));
    const refused = tab.waitForResponse((r) => r.url().endsWith("/api/settings/index") && r.status() === 500);
    await tab.goto("/#/settings?tab=storage");
    await refused;
    expect(await settingElements(tab)).not.toContain("storage/old-copy-days");
  });
});

test("no page of another part draws a setting that is still listed as its own to do", async ({ page: tab }) => {
  const paths = [...new Set((await listed(tab)).filter((e) => elsewhere(e.id)).map((e) => e.page.replaceAll(":", "%3A")))];
  for (const path of paths) {
    await settled(tab, path);
    expect((await settingElements(tab)).filter(elsewhere), path).toEqual([]);
  }
});

test("the kill switch is stopped by a person only: Zorec does not press it", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=automation");
  const sent: string[] = [];
  tab.on("request", (r) => { if (r.method() !== "GET") sent.push(r.url()); });
  expect(await tab.evaluate(() => page.invoke("automation/kill-switch/pause", "press"))).toMatchObject({ ok: false });
  expect(sent).toEqual([]);
});

test("values that are read are in the index: the state, the risk and the reboot sentence", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=automation");
  const value = (id: string) => tab.evaluate(async (i) => { await page.ready(); return page.find(i)?.value; }, id);
  // Another file on the same demo pauses the automation for a moment: either is said.
  expect(["Automation is active", "Automation is paused"]).toContain(await value("automation/kill-switch"));
  expect(await value("automation/security/reboot")).toContain("proposed for the maintenance window");
  expect(await select(tab, "automation/security/timing", "in_window")).toMatchObject({ ok: false }); // a setting is set
  expect(await set(tab, "automation/security/timing", "in_window")).toEqual({ ok: true });
  expect(await value("automation/security/risk")).toContain("a flaw that attackers already use");
});

test.describe("with the answer given here", () => {
  test.use({ serviceWorkers: "block" }); // what it fetches cannot be answered by a test in every browser

  test("the token of the channel is typed by a person, sent apart, and never shown to Zorec", async ({ page: tab }) => {
    await settled(tab, "/settings?tab=notifications");
    let sent: { changes: Record<string, unknown>; secrets: Record<string, string> } | null = null;
    // Answered here: nothing is prepared on the demo the other tests share.
    await tab.route("**/api/settings/changes", (route) => { sent = route.request().postDataJSON(); return route.fulfill({ status: 409, json: { detail: "Nothing would change." } }); });
    await tab.locator('input[name="notifications-token"]').fill("not-a-real-token");
    const band = tab.getByRole("region", { name: "Unsaved changes" });
    await expect(band).toContainText("1 change, not saved");
    expect(await tab.evaluate(async () => { await page.ready(); return JSON.stringify(page.index()); })).not.toContain("not-a-real-token");
    await band.getByRole("button", { name: "Save", exact: true }).click();
    await expect(band).toContainText("Nothing would change.");
    expect(sent!.secrets).toEqual({ "notifications/token": "not-a-real-token" });
    expect(JSON.stringify(sent!.changes)).not.toContain("not-a-real-token");
    await expect(tab.locator('input[name="notifications-token"]')).toHaveValue("not-a-real-token");
  });
});

/** Keeps what the browser saw of one field and of the requests, and returns how to read it:
 * the test below failed now and then in WebKit only, and a failure must say whether the
 * typed value never arrived, was drawn over, or the answer did not come. */
async function watch(tab: Page, field: string): Promise<() => Promise<string>> {
  const started = Date.now();
  const requests: string[] = [];
  const asked = (what: string) => requests.push(`${Date.now() - started} ${what}`);
  tab.on("request", (r) => { if (r.url().includes("/api/")) asked(`> ${r.method()} ${new URL(r.url()).pathname}`); });
  tab.on("response", (r) => { if (r.url().includes("/api/")) asked(`< ${r.status()} ${new URL(r.url()).pathname}`); });
  tab.on("requestfailed", (r) => asked(`failed ${new URL(r.url()).pathname} ${r.failure()?.errorText}`));
  tab.on("pageerror", (e) => asked(`error ${e.message}`));
  await tab.addInitScript((name) => {
    const seen: string[] = ((window as unknown as { seen: string[] }).seen = []);
    const log = (what: string) => seen.push(`${performance.now().toFixed(0)} ${what}, in front: ${(document.activeElement as HTMLElement | null)?.dataset.el ?? document.activeElement?.tagName}`);
    for (const type of ["focusin", "focusout", "beforeinput", "input", "click"])
      document.addEventListener(type, (e) => { const t = e.target as HTMLInputElement; log(`${type} ${t.closest("[data-el]")?.getAttribute("data-el") ?? t.tagName} value=${t.value}`); }, true);
    let last: Element | null = null;
    new MutationObserver(() => {
      const now = document.querySelector(`input[name="${name}"]`);
      if (now !== last) { log(now ? (last ? "the field was made anew" : "the field was made") : "the field is gone"); last = now; }
    }).observe(document, { childList: true, subtree: true });
  }, field);
  return async () => {
    const seen = await tab.evaluate(() => (window as unknown as { seen: string[] }).seen);
    return ["In the page:", ...seen.slice(-30), "Requests:", ...requests.slice(-30)].join("\n");
  };
}

/** Puts a setting back the way a person does: a job, approved. */
async function putBack(tab: Page, id: string, value: unknown) {
  const headers = { "x-csrf-token": (await (await tab.request.get("/api/session")).json()).csrf as string };
  const holds = (await (await tab.request.get("/api/settings/index")).json() as { id: string; value: unknown }[]).find((e) => e.id === id)!.value;
  if (holds === value) return; // the server refuses a change that changes nothing
  const saved = await tab.request.post("/api/settings/changes", { headers, data: { changes: { [id]: value } } });
  expect(saved.ok(), await saved.text()).toBe(true);
  const body = await saved.json();
  const job = "job" in body ? body.job : body;
  expect((await tab.request.post(`/api/jobs/${job.id}/approve`, { headers, data: { fingerprint: job.fingerprint } })).ok()).toBe(true);
  await expect.poll(async () => (await (await tab.request.get(`/api/jobs/${job.id}`)).json()).job.state).toBe("succeeded");
}

test("how long the old copy of a moved application is kept is changed by a job, within its limits", async ({ page: tab }) => {
  const seen = await watch(tab, "storage-old-copy-days");
  await settled(tab, "/settings?tab=storage");
  const days = tab.getByLabel("Days the old copy of a moved application is kept");
  const band = tab.getByRole("region", { name: "Unsaved changes" });
  const save = () => band.getByRole("button", { name: "Save", exact: true }).click();
  const before = await days.inputValue();
  /** Types a value and saves it; a failure names what was typed, what the setting held when
   * the test began, and where it got stuck (a first such case is in issue #832). */
  const put = (value: string) => {
    const at = `typed ${value}, started at ${before}`;
    return test.step(at, async () => {
      await days.fill(value);
      await expect(days, at).toHaveValue(value);
      await expect(band, `${at}: nothing to save`).toBeVisible();
      await save();
    });
  };
  try {
    // The server says what is wrong, where it was changed.
    await put("366");
    await expect(band.getByRole("alert")).toContainText("365");
    await put("1.5");
    await expect(band.getByRole("alert")).toContainText("whole number");
    // Each step changes something, whatever the demo held when the test began.
    for (const value of ["0", "365", "30"].filter((v, i) => i > 0 || v !== before)) {
      await put(value);
      await approveChange(tab);
      await expect(days).toHaveValue(value);
      await expect(band).toHaveCount(0);
    }
  } catch (failed) {
    console.log(await seen());
    throw failed;
  } finally {
    await putBack(tab, "storage/old-copy-days", Number(before));
  }
});

test("the address of the app says which one it would be", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=notifications");
  await expect(tab.locator('[data-el="notifications/app-address"]')).toContainText(new URL(tab.url()).origin);
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("one choice instead of thirteen tabs, and nothing sticks out", async ({ page: tab }) => {
    for (const where of ["ai", "automation", "notifications", "general"]) {
      await settled(tab, `/settings?tab=${where}`);
      expect(await sticksOut(tab), where).toEqual({ out: [], overflow: 0 });
    }
    const summary = tab.locator("details.tabs-choose > summary");
    await expect(summary).toContainText("Appearance and language");
    await summary.click();
    await tab.getByRole("tab", { name: "Notifications" }).click();
    await expect(tab).toHaveURL(/tab=notifications/);
    await expect(summary).toContainText("Notifications");
  });

  test("what came of a change is said where it was made, in sight", async ({ page: tab }) => {
    await settled(tab, "/settings?tab=automation");
    // A setting no other file changes: on the shared demo a newer job for the same setting
    // withdraws the one that waits.
    await tab.getByLabel("Cooldown (min)").fill("135");
    const band = tab.getByRole("region", { name: "Unsaved changes" });
    await band.getByRole("button", { name: "Save", exact: true }).click();
    await tab.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
    const why = tab.getByText("Not changed yet: the job waits under Jobs.");
    await expect(why).toBeInViewport();
    await expect(band).toContainText("Not changed yet");
    const reason = await tab.evaluate(async () => { await page.ready(); return page.find("automation/band/why")?.value; });
    expect(reason).toContain("Not changed yet");
    const jobs = await (await tab.request.get("/api/jobs")).json();
    // Other files change settings on the same demo: this test withdraws only its own job.
    const waiting = jobs.find((j: { state: string; steps: { effect: string }[] }) => j.state === "awaiting_approval" && j.steps.some((step) => step.effect.includes("→ 135")));
    const headers = { "x-csrf-token": (await (await tab.request.get("/api/session")).json()).csrf };
    expect((await tab.request.post(`/api/jobs/${waiting.id}/reject`, { headers, data: { reason: "" } })).ok()).toBe(true);
  });
});

test("a sentence that stands over a box of settings is not said again below them", async ({ page: tab }) => {
  await settled(tab, "/settings?tab=automation");
  for (const sentence of ["Reboots and updates start only here – except for acute risk.", "How often OpsTend may touch the same target before it asks you."])
    await expect(tab.getByText(sentence)).toHaveCount(1);
});

test.describe("what stands in the way is in the index", () => {
  test.use({ serviceWorkers: "block" }); // what it fetches cannot be answered by a test in every browser

  for (const where of ["automation", "notifications", "ai"])
    test(`why the ${where} page could not be loaded`, async ({ page: tab }) => {
      await tab.route("**/api/settings/index", (route) => route.fulfill({ status: 500, json: { detail: "The list is not there." } }));
      await settled(tab, `/settings?tab=${where}`);
      await expect(tab.locator(`[data-el="${where}/not-loaded"]`)).toHaveText("The list is not there.");
      expect(await tab.evaluate(async (id) => { await page.ready(); return page.find(id)?.value; }, `${where}/not-loaded`)).toBe("The list is not there.");
    });

  test("why nothing can be changed on a machine cut off from the cluster", async ({ page: tab }) => {
    await tab.route("**/api/overview", async (route) => {
      const response = await route.fetch();
      const data = await response.json();
      await route.fulfill({ response, json: { ...data, cluster: { ...data.cluster, island: { since: "2026-01-01T00:00:00Z", state_from: "2026-01-01T00:00:00Z" } } } });
    });
    await settled(tab, "/settings?tab=automation");
    await expect(tab.locator('[data-el="automation/cut-off"]')).toContainText("cut off from the cluster");
    expect(await tab.evaluate(async () => { await page.ready(); return page.find("automation/cut-off")?.value; })).toContain("cut off from the cluster");
  });
});

// The answer is held back by a route, which does not see what a service worker passes on.
test.describe("a change that waits", () => {
  test.use({ serviceWorkers: "block" });

  test("what is chosen while a change of the backup targets waits is not thrown away", async ({ page: tab }) => {
    await settled(tab, "/settings?tab=storage");
    const rows = tab.locator('[data-el^="storage/rules/"].line');
    const first = await rows.first().getAttribute("data-el");
    let answer = () => {};
    const held = new Promise<void>((done) => { answer = done; });
    let asked = false;
    await tab.route("**/api/storage/rules", async (route) => {
      asked = true;
      await held;
      await route.fulfill({ json: {} });
    });
    await tab.locator(`[data-el="${first}/down"]`).click();
    const password = tab.locator('input[name="account-password"]');
    if (await password.count()) await password.fill("anything");
    await tab.getByRole("button", { name: "Save the backup targets" }).click();
    await expect.poll(() => asked).toBe(true);
    const daily = tab.locator(`[data-el="${first}/daily"] input`);
    await daily.fill("3");
    const reloaded = tab.waitForResponse((r) => r.url().endsWith("/api/storage"));
    answer();
    await reloaded;
    await tab.waitForLoadState("networkidle");
    await expect(daily).toHaveValue("3");
    await expect(rows.nth(1)).toHaveAttribute("data-el", first!);
  });
});
