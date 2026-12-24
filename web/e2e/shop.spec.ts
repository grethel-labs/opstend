import { expect, test } from "@playwright/test";
import { overview } from "./shop-fixtures";

test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

/** A rule is put forward in the band at the bottom. The server is answered in these tests, so no job. */
async function saveRule(page: import("@playwright/test").Page) {
  await page.locator(".saveband").getByRole("button", { name: "Save" }).click();
}

test.beforeEach(async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: overview }));
});

test("one tile per program in two sections, built from the overview alone", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.getByRole("heading", { name: "Applications", level: 1 })).toBeVisible();
  const installed = page.getByTestId("section-installed");
  const available = page.getByTestId("section-available");
  await expect(installed.getByTestId("program-tile")).toHaveCount(6);
  await expect(available.getByTestId("program-tile")).toHaveCount(3);
  // One AI-gateway tile, with the variant it runs; the variants are not tiles.
  const ai = installed.getByTestId("program-tile").and(page.locator('[data-program="inference"]'));
  await expect(ai).toHaveCount(1);
  await expect(ai.getByText("GPU (Vulkan)")).toBeVisible();
  await expect(page.getByText("Speech", { exact: true })).toHaveCount(1);
});

test("the update band shows one state with its sentence", async ({ page }) => {
  await page.goto("/#/apps");
  const band = (id: string) => page.locator(`[data-program="${id}"]`).getByTestId("update-band");
  await expect(band("inference")).toHaveAttribute("data-state", "scheduled");
  await expect(band("vaultwarden")).toContainText("Step 3 of 6");
  await expect(band("jellyfin")).toHaveAttribute("data-state", "available");
  await expect(band("paperless")).toHaveAttribute("data-state", "taken_back");
  await expect(band("postgres")).toHaveCount(0);
});

test("system services and sandboxes are marked; a sandbox whose checks passed can be taken into operation", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.locator('[data-program="postgres"]').getByText("System service")).toBeVisible();
  const sandbox = page.locator('[data-program="whoami"]');
  await expect(sandbox.getByText(/Sandbox until/)).toBeVisible();
  await expect(sandbox.getByRole("button", { name: "Take into operation" })).toBeVisible();
});

test("search, filters with counts and categories narrow the tiles", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.getByRole("button", { name: /^Updates/ })).toContainText("4");
  await page.getByRole("button", { name: /^Updates/ }).click();
  await expect(page.getByTestId("program-tile")).toHaveCount(4);
  await page.getByRole("button", { name: /^All \d/ }).click();
  await page.getByRole("searchbox", { name: "Search applications" }).fill("kuma");
  await expect(page.getByTestId("program-tile")).toHaveCount(1);
  await page.getByRole("searchbox", { name: "Search applications" }).fill("zzz nothing");
  await expect(page.getByTestId("shop-empty")).toBeVisible();
  await page.getByRole("searchbox", { name: "Search applications" }).fill("");
  await page.getByRole("combobox", { name: "Categories" }).selectOption({ label: "AI" });
  await expect(page.getByTestId("program-tile")).toHaveCount(2);
});

test("the status line says when it looked; Look now asks for a look", async ({ page }) => {
  const asked: string[] = [];
  await page.route("**/api/catalog/published/look", (route) => { asked.push("look"); return route.fulfill({ json: { looking: true } }); });
  await page.goto("/#/apps");
  await expect(page.getByTestId("shop-status")).toContainText("3 sources");
  await page.getByRole("button", { name: "Look now" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Look now" }).click();
  await expect.poll(() => asked).toEqual(["look"]);
  await expect(page.getByTestId("update-default")).toContainText("Fully automatic with Zorec");
});

test("a found service is tried by taking it into the catalog first", async ({ page }) => {
  let key = "";
  await page.route("**/api/catalog/published/take", (route) => { key = route.request().postDataJSON().key; return route.fulfill({ json: { saved: "found-svc" } }); });
  await page.goto("/#/apps");
  const tile = page.locator('[data-program="found-svc"]');
  await expect(tile.getByText("Signature verified")).toBeVisible();
  await tile.getByRole("button", { name: "Try it in a sandbox" }).click();
  await expect.poll(() => key).toBe("grethel-labs/found@abc");
});

test("the page has no list of program ids in it", async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs: [{ ...overview.programs[7], id: "brand-new", name: "Brand new" }] } }));
  await page.goto("/#/apps");
  await expect(page.locator('[data-program="brand-new"]')).toBeVisible();
});

test("the fleet's rule is chosen on the page; the switches belong to the autonomous rule", async ({ page }) => {
  const saved: unknown[] = [];
  await page.route("**/api/apps/update-default", (route) => {
    if (route.request().method() === "PUT") { saved.push(route.request().postDataJSON()); return route.fulfill({ json: {} }); }
    return route.fulfill({ json: { policy: "automatic", options: { majors: false, wider_rights: false } } });
  });
  await page.goto("/#/apps");
  const rule = page.getByTestId("update-default");
  await expect(rule.getByLabel("Also new major versions")).toHaveCount(0);
  await rule.getByRole("combobox").selectOption("autonomous");
  await saveRule(page);
  await expect.poll(() => saved).toEqual([{ policy: "autonomous", options: { majors: false, wider_rights: false } }]);
});

test("a rule chosen the moment the menu is drawn is not taken back", async ({ page }) => {
  await page.route("**/api/apps/update-default", (route) => route.fulfill({ json: { policy: "automatic", options: { majors: false, wider_rights: false } } }));
  await page.addInitScript(() => {
    // Chooses as soon as the menu is on the page: before React has run the effects of that draw,
    // where a quick person, or a test on a busy machine, can be.
    new MutationObserver((_, watcher) => {
      const menu = document.querySelector<HTMLSelectElement>('[data-testid="update-default"] select');
      if (!menu) return;
      watcher.disconnect();
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(menu, "autonomous");
      menu.dispatchEvent(new Event("change", { bubbles: true }));
      menu.dataset.chosen = "yes";
    }).observe(document, { childList: true, subtree: true });
  });
  await page.goto("/#/apps");
  const menu = page.getByTestId("update-default").getByRole("combobox");
  await expect(menu).toHaveAttribute("data-chosen", "yes");
  await expect(page.locator(".saveband").getByRole("button", { name: "Save" })).toBeVisible();
  await expect(menu).toHaveValue("autonomous");
});

test("an application's rule shows the switches, the report link and the note for older nodes", async ({ page }) => {
  const saved: unknown[] = [];
  await page.route("**/api/workloads/ai/updates", (route) => route.fulfill({ json: { workload: "ai", name: "AI gateway", policy: "autonomous", options: { majors: true, wider_rights: false },
    review: "ai:1.7.0", review_note: "One node is older: autonomous works like automatic there.", checked_at: null, error: "", items: [], adapter: null } }));
  await page.route("**/api/workloads/ai/update-policy", (route) => { saved.push(route.request().postDataJSON()); return route.fulfill({ json: {} }); });
  await page.route("**/api/apps/programs/inference", (route) => route.fulfill({ json: { ...overview.programs[0], variants: [] } }));
  await page.goto("/#/apps/program/inference");
  await expect(page.getByLabel("Also new major versions")).toBeChecked();
  await expect(page.getByText("One node is older")).toBeVisible();
  await expect(page.getByRole("link", { name: "Zorec's report" })).toBeVisible();
  await page.getByLabel("Also when it may do more").click();
  await saveRule(page);
  await expect.poll(() => saved).toEqual([{ updates: "autonomous", options: { majors: true, wider_rights: true } }]);
  await expect(page.getByText("brings false alarms")).toBeVisible();
  await page.getByLabel("Also fixes with a marked line in their notes").click();
  await saveRule(page);
  await expect.poll(() => saved.at(-1)).toMatchObject({ options: { marked_fixes: true } });
});

test("a waiting version is a mark on the tile, once", async ({ page }) => {
  const programs = overview.programs.map((p) => p.id === "kuma" ? { ...p, waiting: { version: "2.1.0", status: "waits", reasons: [] } } : p.id === "jellyfin" ? { ...p, waiting: { version: "1.3.0", status: "found", reasons: [] } } : p);
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs } }));
  await page.goto("/#/apps");
  await expect(page.locator('[data-program="kuma"]').getByTestId("waiting-mark")).toHaveText("Version 2.1.0 waits for an administrator");
  await expect(page.locator('[data-program="jellyfin"]').getByTestId("waiting-mark")).toHaveText("Version 1.3.0 published");
  await expect(page.getByTestId("waiting-mark")).toHaveCount(2);
});

test("category ids of the catalog are shown with readable names", async ({ page }) => {
  const programs = overview.programs.map((p) => ({ ...p, category: p.category.toLowerCase() }));
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs } }));
  await page.goto("/#/apps");
  const options = page.getByRole("combobox", { name: "Categories" }).locator("option");
  await expect(options.filter({ hasText: /^AI$/ })).toHaveCount(1);
  await expect(options.filter({ hasText: /^Security$/ })).toHaveCount(1);
});

test("the band's second line holds only data of its own: reasons, progress, time; without them there is none", async ({ page }) => {
  const programs = overview.programs.map((p) => p.id === "jellyfin"
    ? { ...p, instances: p.instances.map((i) => ({ ...i, update: { ...i.update!, version: "1.2.0", text: "Version 1.2.0 is available." } })) }
    : p.id === "paperless" ? { ...p, instances: p.instances.map((i) => ({ ...i, update: { ...i.update!, reasons: [{ text: "The probe on /health failed.", kind: "probe" }] } })) } : p);
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs } }));
  await page.goto("/#/apps");
  const none = page.locator('[data-program="jellyfin"]').getByTestId("update-band");
  await expect(none).toContainText("Update 1.2.0 available");
  await expect(none.locator(".band-detail")).toHaveCount(0);
  await expect(none).not.toContainText("is available");
  await expect(page.locator('[data-program="paperless"]').getByTestId("update-band").locator(".band-detail")).toHaveText("The probe on /health failed.");
  await expect(page.locator('[data-program="vaultwarden"]').getByTestId("update-band").locator(".band-detail")).toHaveText("Step 3 of 6");
});

test("what an adapter fills decides the setup button, from one table of slots, never from an id", async ({ page }) => {
  const withSlot = (id: string, slot: string) => overview.programs.map((p) => p.id === id ? { ...p, variants: p.variants.map((v) => ({ ...v, provides: [slot] })) } : p);
  const programs = withSlot("kuma", "public-entry").map((p) => p.id === "speech" ? { ...p, variants: p.variants.map((v) => ({ ...v, provides: ["ai-model"] })) } : p);
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs } }));
  await page.goto("/#/apps");
  const kuma = page.locator('[data-testid="program-tile"][data-program="kuma"]');
  await expect(kuma.getByRole("link", { name: "Set up public access" })).toHaveAttribute("href", "#/settings?tab=entry");
  await expect(kuma.getByRole("link", { name: "Install" })).toHaveCount(0);
  const speech = page.locator('[data-testid="program-tile"][data-program="speech"]');
  await expect(speech.getByRole("link", { name: "Set up Inference" })).toHaveAttribute("href", "#/settings?tab=inference");
  await expect(speech.getByRole("link", { name: "Install" })).toBeVisible();
});

test("a program whose variants all need no internet says so on its tile", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.locator('[data-testid="program-tile"][data-program="kuma"]')).toContainText("No internet");
});

test("a failing overview shows the error and lets you try again", async ({ page }) => {
  let failing = true;
  await page.route("**/api/apps/overview", (route) =>
    failing ? route.fulfill({ status: 500, json: { detail: "The overview could not be built." } }) : route.fulfill({ json: overview }));
  await page.goto("/#/apps");
  const error = page.getByTestId("shop-error");
  await expect(error).toBeVisible();
  failing = false;
  await error.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByTestId("section-installed")).toBeVisible();
});

const LONG = "Open port 8085 for web: port 8085 on 10.94.0.20 is already used by python3 (pid 2345, /usr/bin/python3 -m http.server 8085 --bind 0.0.0.0 --directory /srv/shared/www-root-of-a-very-long-name) so the new version could not start.";

for (const [name, size] of [["desktop", { width: 1440, height: 900 }], ["phone", { width: 390, height: 844 }]] as const) {
  test(`a long reason stays inside the band and is cut after three lines with the whole text as tooltip (${name})`, async ({ page }) => {
    await page.setViewportSize(size);
    const programs = overview.programs.map((p) => p.id === "paperless"
      ? { ...p, instances: p.instances.map((i) => ({ ...i, update: { ...i.update!, state: "taken_back" as const, reasons: [{ text: LONG }] } })) } : p);
    await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs } }));
    await page.goto("/#/apps");
    const tile = page.getByTestId("program-tile").and(page.locator('[data-program="paperless"]'));
    const band = tile.getByTestId("update-band");
    const detail = band.locator(".band-detail");
    await expect(detail).toHaveAttribute("title", LONG);
    const [t, b, d, line] = await Promise.all([
      tile.boundingBox(), band.boundingBox(), detail.boundingBox(),
      detail.evaluate((e) => parseFloat(getComputedStyle(e).lineHeight)),
    ]);
    expect(b!.x).toBeGreaterThanOrEqual(t!.x);
    expect(b!.x + b!.width).toBeLessThanOrEqual(t!.x + t!.width);
    expect(d!.height).toBeLessThanOrEqual(line * 3 + 1);
    expect(await band.evaluate((e) => e.scrollWidth <= e.clientWidth)).toBe(true);
  });
}

test("the band never repeats the tile's own link: one instance has one link to it, several keep the band's own as Details", async ({ page }) => {
  const taken = (i: (typeof overview.programs)[number]["instances"][number]) => ({ ...i, update: { ...i.update!, state: "taken_back" as const, review: null, reasons: [{ text: "The probe failed." }] } });
  const programs = overview.programs.map((p) => p.id === "paperless"
    ? { ...p, instances: p.instances.map(taken) }
    : p.id === "vaultwarden" ? { ...p, instances: [...p.instances.map(taken), { ...taken(p.instances[0]), workload: "vaultwarden-2", name: "Vaultwarden 2" }] } : p);
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs } }));
  await page.goto("/#/apps");
  const paperless = overview.programs.find((p) => p.id === "paperless")!.instances[0].workload;
  const vault = overview.programs.find((p) => p.id === "vaultwarden")!.instances[0].workload;
  const one = page.getByTestId("program-tile").and(page.locator('[data-program="paperless"]'));
  await expect(one.getByTestId("update-band")).toContainText("taken back");
  await expect(one.locator(`a[href$="#/apps/${paperless}"]`)).toHaveCount(1);
  await expect(one.getByTestId("update-band").getByRole("link")).toHaveCount(0);
  const several = page.getByTestId("program-tile").and(page.locator('[data-program="vaultwarden"]'));
  await expect(several.getByRole("link", { name: "Open", exact: true })).toHaveAttribute("href", /#\/apps\/program\/vaultwarden$/);
  await expect(several.getByTestId("update-band").getByRole("link", { name: "Details", exact: true })).toHaveAttribute("href", new RegExp(`#/apps/${vault}$`));
});

const planned = (job: { id: string; state: string; title: string } | null | undefined) => {
  const o = structuredClone(overview);
  const i = o.programs.find((p) => p.id === "whoami")!.instances[0];
  i.state = "draft";
  i.checks_passed = false;
  if (job !== undefined) i.job = job;
  return o;
};

for (const c of [
  { name: "waits for approval", job: { id: "j1", state: "awaiting_approval", title: "t" }, text: "Waits for approval", link: "Open the job", href: "#/jobs/j1" },
  { name: "is on its way", job: { id: "j2", state: "running", title: "t" }, text: "Starting", link: "Open the job", href: "#/jobs/j2" },
  { name: "was declined", job: { id: "j3", state: "rejected", title: "t" }, text: "Not started: declined", link: "Open the job", href: "#/jobs/j3" },
  { name: "failed", job: { id: "j4", state: "failed", title: "t" }, text: "Not started: failed", link: "Open the job", href: "#/jobs/j4" },
  { name: "is being verified", job: { id: "j5", state: "verifying", title: "t" }, text: "Starting", link: "Open the job", href: "#/jobs/j5" },
  { name: "was cancelled", job: { id: "j6", state: "cancelled", title: "t" }, text: "Not started: cancelled", link: "Open the job", href: "#/jobs/j6" },
  { name: "was rolled back", job: { id: "j7", state: "rolled_back", title: "t" }, text: "Not started: rolled back", link: "Open the job", href: "#/jobs/j7" },
  { name: "has a job in a state this page does not know", job: { id: "j8", state: "something_new", title: "t" }, text: "Not started", link: "Open the job", href: "#/jobs/j8" },
  { name: "has no job information (old node)", job: undefined, text: "Not started", link: "Open", href: "#/apps/who" },
]) {
  test(`a planned sandbox that ${c.name} never looks like a running one`, async ({ page }) => {
    await page.route("**/api/apps/overview", (route) => route.fulfill({ json: planned(c.job) }));
    await page.goto("/#/apps");
    const tile = page.locator('[data-program="whoami"]');
    await expect(tile.getByText(c.text, { exact: true })).toBeVisible();
    await expect(tile.getByText(/Cleared away at .* if not started/)).toBeVisible();
    await expect(tile.getByText(/Sandbox until/)).toHaveCount(0);
    await expect(tile.getByRole("link", { name: c.link, exact: true })).toHaveAttribute("href", c.href);
    await expect(tile.getByRole("button", { name: "Take into operation" })).toHaveCount(0);
  });
}

test("the program page says the same for a planned instance", async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: planned({ id: "j1", state: "awaiting_approval", title: "t" }) }));
  await page.route("**/api/apps/programs/whoami", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    body.instances = planned({ id: "j1", state: "awaiting_approval", title: "t" }).programs.find((p) => p.id === "whoami")!.instances;
    await route.fulfill({ json: body });
  });
  await page.goto("/#/apps/program/whoami");
  const row = page.getByTestId("instance-row");
  await expect(row.getByText("Waits for approval")).toBeVisible();
  await expect(row.getByRole("link", { name: "Open the job" })).toHaveAttribute("href", "#/jobs/j1");
});

test("a program with only a planned sandbox sits under not installed, with its tile and pill", async ({ page }) => {
  const o = structuredClone(overview);
  const i = o.programs.find((p) => p.id === "whoami")!.instances[0];
  i.state = "draft";
  i.checks_passed = false;
  i.job = { id: "j1", state: "awaiting_approval", title: "t" };
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: o }));
  await page.goto("/#/apps");
  const tile = page.locator('[data-program="whoami"]');
  await expect(page.getByTestId("section-available").locator('[data-program="whoami"]')).toHaveCount(1);
  await expect(page.getByTestId("section-installed").locator('[data-program="whoami"]')).toHaveCount(0);
  await expect(tile.getByText("Waits for approval")).toBeVisible();
  await page.goto("/#/apps?filter=sandboxes");
  await expect(page.locator('[data-program="whoami"]')).toHaveCount(1);
});
