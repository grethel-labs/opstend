import { expect, test, type Page } from "@playwright/test";
import { settled } from "./pages";

// Installing and moving: the steps are stations, a drawing shows where the application will
// sit and what flows, the way on is a bar at the bottom, and after the start the list is back.

test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const index = (page: Page) => page.evaluate(async () => { await window.page!.ready(); return window.page!.index(); });
const next = (page: Page) => page.getByRole("button", { name: "Next" });
/** The step "Where and how" of a program (the test service), with its hosts read. */
async function toWhere(page: Page, short: string, program = "whoami") {
  await page.goto(`/#/apps/install/${program}`);
  await page.locator('[name="app-id"]').fill(short);
  await next(page).click();
  await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
}

test("the steps say where one is and what comes next", async ({ page }) => {
  await page.goto("/#/apps/install/whoami");
  await expect(page.locator('[aria-current="step"]')).toHaveText("Step 1 of 3: Settings");
  await expect(page.locator(".app-way")).toContainText("Then: Where and how");
  await expect(page.locator(".app-way .stations")).toBeVisible();
});

test("where it goes is drawn, and free says what it means", async ({ page }) => {
  await toWhere(page, "whoami-where");
  await expect(page.locator(".hostbox")).toHaveAttribute("aria-label", /Whoami test service.*sandbox/i);
  await expect(page.locator('[data-el="install/host"]')).toContainText(/CPU · [\d.]+ GB not yet promised to applications/);
  await expect(page.locator('[data-el="install/hosts"]')).toContainText("A host can be idle and still have little left");
});

test("the check draws what flows", async ({ page }) => {
  await toWhere(page, "whoami-check");
  await next(page).click();
  await expect(page.locator(".flow")).toHaveAttribute("aria-label", /comes in|In from/);
  await expect(page.locator(".hostbox")).toBeVisible();
  await expect(page.getByText("No internet access.")).toBeVisible({ timeout: 15_000 });
});

// Home Assistant, which no other test installs: the files share one demo, and app.spec.ts expects the
// test service to be not installed.
test("after the start the list is back and shows the way of the job", async ({ page }) => {
  await toWhere(page, `ha-back-${Date.now() % 100000}`, "home-assistant");
  await next(page).click();
  await page.getByRole("button", { name: "Start the sandbox" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/apps$/);
  await expect(page.locator('[data-testid="program-tile"][data-program="home-assistant"]')).toContainText(/Sandbox|Install/);
});

test("on a phone the way on stays at the lower edge", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#/apps/install/whoami");
  await expect(next(page)).toBeInViewport();
});

test("every control of the installation has a name and one id, and typing changes nothing", async ({ page }) => {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET" && !/\/api\/(zorec|workloads\/preview)/.test(r.url())) sent.push(`${r.method()} ${r.url()}`); });
  await settled(page, "/apps/install/whoami");
  const entries = await index(page);
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
  expect(entries.filter((e) => !e.name)).toEqual([]);
  expect(entries.map((e) => e.id)).toContain("install/id");
  await page.getByTestId("advanced").locator("summary").first().click();
  await page.locator('input[name="egress"][value="allowlist"]').check();
  await page.locator('[name="egress-hosts"]').fill("example.org");
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
  expect(sent).toEqual([]);
});

test("a move shows from where to where, and what is free there", async ({ page }) => {
  await page.route("**/api/workloads/mqtt-broker/move-targets", (route) => route.fulfill({ json: {
    blockers: [], address: null, address_hint: null, lan: false,
    targets: [{ host_id: "h2", name: "second-box", fits: true, reasons: [], free_cpu: 2, free_memory_mb: 2048 }],
  } }));
  await settled(page, "/apps/mqtt-broker");
  await page.getByTestId("app-actions").getByText("More", { exact: true }).click();
  await page.getByRole("button", { name: "Move to another host" }).click();
  const dialog = page.getByTestId("move-dialog");
  await expect(dialog.locator(".flow")).toHaveAttribute("aria-label", /pi-sensor.*second-box/);
  await expect(dialog).toContainText("2 CPU and 2048 MB memory not yet promised to applications");
});

test("an overtaken preview does not win over the last selection", async ({ page }) => {
  let calls = 0;
  await page.route("**/api/workloads/preview", async (route) => {
    const nth = ++calls;
    const response = await route.fetch();
    const body = await response.json();
    body.candidates[0].name = `answer-${nth}`;
    if (nth === 1) await new Promise((over) => setTimeout(over, 2000));
    await route.fulfill({ response, json: body }).catch(() => undefined);
  });
  await page.goto("/#/apps/install/whoami");
  await page.locator('[name="app-id"]').fill("whoami-late");
  const first = page.waitForRequest("**/api/workloads/preview");
  await next(page).click();
  await first;
  const late = page.waitForResponse("**/api/workloads/preview");
  await page.locator('input[name="env"][value="production"]').check();
  await expect(page.locator('[data-el="install/host"]')).toContainText("answer-2");
  await late;
  await page.waitForTimeout(2500); // the first answer arrives after the second
  await expect(page.locator('[data-el="install/host"]')).toContainText("answer-2");
});

test("a preview that fails says why, on the check too", async ({ page }) => {
  await page.route("**/api/workloads/preview", (route) => route.fulfill({ status: 500, json: { detail: "the hosts could not be read" } }));
  await page.goto("/#/apps/install/whoami");
  await page.locator('[name="app-id"]').fill("whoami-fail");
  await next(page).click();
  await expect(page.getByRole("alert")).toContainText("the hosts could not be read");
  await next(page).click();
  await expect(page.getByRole("alert")).toContainText("the hosts could not be read");
});

const said = async (page: Page, id: string) => (await index(page)).find((e) => e.id === id)?.value ?? "";

test("the index says the check's lines and steps before anything starts", async ({ page }) => {
  await toWhere(page, "whoami-said");
  await next(page).click();
  await expect(page.locator(".checklist")).toContainText("No internet access.", { timeout: 15_000 });
  expect(await said(page, "install/flows/lines")).toContain("✓ No internet access.");
  expect(await said(page, "install/steps/list")).toContain("1. ");
});

test("the index says the isolation lines of an application", async ({ page }) => {
  await settled(page, "/apps/mqtt-broker");
  await expect(page.locator(".checklist")).toBeVisible();
  expect(await said(page, "apps/mqtt-broker/flows/lines")).toMatch(/^[✓!] \S/);
});

test("a refused preview is said once", async ({ page }) => {
  await page.route("**/api/workloads/preview", (route) => route.fulfill({ status: 500, json: { detail: "the hosts could not be read" } }));
  await page.goto("/#/apps/install/whoami");
  await page.locator('[name="app-id"]').fill("whoami-once");
  for (const _ of ["where", "check"]) {
    await next(page).click();
    await expect(page.getByText("the hosts could not be read")).toHaveCount(1);
  }
});

test("every way to run it has a name people can read", async ({ page }) => {
  await toWhere(page, "whoami-names");
  await expect(page.locator('[data-el="install/runtime"]')).toContainText("Virtual machine on Proxmox");
  await expect(page.locator('[data-el="install/runtime"]')).not.toContainText(/proxmox-vm|libvirt-vm/);
});

test("adding a path says why it cannot be added", async ({ page }) => {
  await page.route("**/api/workloads", async (route) => {
    const response = await route.fetch();
    const body: { services: { ports: unknown[] }[] }[] = await response.json();
    body.forEach((w) => w.services.forEach((s) => { s.ports = []; }));
    await route.fulfill({ response, json: body });
  });
  await page.goto("/#/apps/install/whoami");
  await page.getByTestId("advanced").locator("summary").first().click();
  await expect(page.getByRole("button", { name: "Add path" })).toHaveAttribute("title", "The chosen application has no port.");
});

test("a move without a known host draws only where to", async ({ page }) => {
  await page.route("**/api/workloads/mqtt-broker", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), host: null } });
  });
  await page.route("**/api/workloads/mqtt-broker/move-targets", (route) => route.fulfill({ json: {
    blockers: [], address: null, address_hint: null, lan: false,
    targets: [{ host_id: "h2", name: "second-box", fits: true, reasons: [], free_cpu: 2, free_memory_mb: 2048 }],
  } }));
  await settled(page, "/apps/mqtt-broker");
  await page.getByTestId("app-actions").getByText("More", { exact: true }).click();
  await page.getByRole("button", { name: "Move to another host" }).click();
  await expect(page.getByTestId("move-dialog").locator(".flow")).toHaveAttribute("aria-label", "MQTT Broker moves to second-box.");
});

// Jellyfin starts with "only selected hosts", so the field is drawn as soon as the adapter is read.
// Typed into at that very moment (only a script can: the section is still closed), the text stays.
test("hosts typed the moment the field is drawn are not taken back", async ({ page }) => {
  await page.addInitScript(() => {
    new MutationObserver((_, seen) => {
      const field = document.querySelector<HTMLTextAreaElement>('[name="egress-hosts"]');
      if (!field) return;
      seen.disconnect();
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(field, "typed.example.org");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    }).observe(document, { childList: true, subtree: true });
  });
  await page.goto("/#/apps/install/jellyfin");
  await page.getByTestId("advanced").locator("summary").first().click();
  await expect(page.locator('[name="egress-hosts"]')).toHaveValue("typed.example.org");
});
