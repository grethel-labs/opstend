import { expect, test, type Page } from "@playwright/test";
import { approveChange, settled } from "./pages";

// The page of one application: what waits for a person stands on top, a drawing shows where it
// runs and one what flows, the past is a line, and a change is saved with a band.

test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const index = (page: Page) => page.evaluate(async () => { await window.page!.ready(); return window.page!.index(); });
const writes = (page: Page) => {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET" && !r.url().includes("/api/zorec")) sent.push(`${r.method()} ${new URL(r.url()).pathname}`); });
  return sent;
};

/** The demo's MQTT broker with a job that waits for approval and one a person approved. */
async function withJobs(page: Page) {
  await page.route("**/api/workloads/mqtt-broker", async (route) => {
    const detail = await (await route.fetch()).json();
    const job = { ...detail.jobs[0], category: "deploy", reason: "" };
    detail.jobs = [
      { ...job, id: "j-wait", title: "Update MQTT Broker", state: "awaiting_approval", approved_by: null, requested_by: "admin" },
      { ...job, id: "j-done", title: "Restart MQTT Broker", state: "succeeded", approved_by: "policy", requested_by: "system" },
      { ...job, id: "j-hand", title: "Deploy MQTT Broker", state: "succeeded", approved_by: "admin", requested_by: "admin" },
    ];
    await route.fulfill({ json: detail });
  });
}

test("what waits for a person stands first, then where it runs and what flows", async ({ page }) => {
  await withJobs(page);
  await settled(page, "/apps/mqtt-broker");
  const waits = page.getByTestId("app-waiting");
  await expect(waits.getByRole("link", { name: "Open the job" })).toHaveAttribute("href", "#/jobs/j-wait");
  const where = page.getByTestId("app-where");
  expect((await where.boundingBox())!.y).toBeGreaterThan((await waits.boundingBox())!.y);
  await expect(where.locator(".hostbox")).toHaveAttribute("aria-label", /MQTT Broker.*pi-sensor/);
  await expect(where.getByRole("link", { name: "mqtt-broker-broker" })).toHaveAttribute("href", /#\/guests\//);
  await expect(page.getByTestId("app-flows").locator(".flow")).toHaveAttribute("aria-label", /1883/);
  await expect(page.getByTestId("app-flows").getByRole("button", { name: "Change" })).toBeVisible();
});

test("with nothing open the drawing says so in whole sentences", async ({ page }) => {
  await page.route("**/api/workloads/mqtt-broker", async (route) => {
    const detail = await (await route.fetch()).json();
    const w = detail.workload;
    w.network = { egress: "none", egress_hosts: [] };
    w.connections = [];
    for (const service of w.services) for (const port of service.ports) port.exposure = "internal";
    await route.fulfill({ json: detail });
  });
  await settled(page, "/apps/mqtt-broker");
  await expect(page.getByTestId("app-flows").locator(".flow")).toHaveAttribute("aria-label", "Nothing comes in from outside. Nothing goes out.");
});

test("the past is a line that says who did it", async ({ page }) => {
  await withJobs(page);
  await settled(page, "/apps/mqtt-broker");
  const line = page.locator('[data-el="apps/mqtt-broker/past"] .timeline');
  await expect(line.locator(".event")).toHaveCount(3);
  await expect(line.locator(".event.by-opstend")).toContainText(["Restart MQTT Broker"]);
  await expect(line.locator(".event.by-person").last()).toContainText("Deploy MQTT Broker");
  await expect(line.getByRole("link", { name: "Restart MQTT Broker" })).toHaveAttribute("href", "#/jobs/j-done");
});

test("on a phone two actions stand out and the rest sit behind More", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await settled(page, "/apps/mqtt-broker");
  const actions = page.getByTestId("app-actions");
  await expect(actions.getByRole("button", { name: "Restart", exact: true })).toBeVisible();
  await expect(actions.getByRole("button", { name: "Remove" })).toBeHidden();
  await actions.getByText("More", { exact: true }).click();
  await expect(actions.getByRole("button", { name: "Remove" })).toBeVisible();
  await expect(actions.getByRole("button", { name: "Run checks" })).toBeVisible();
  expect((await actions.boundingBox())!.y).toBeLessThan(844 * 2);
});

test("an offered version is a way from the running one", async ({ page }) => {
  await settled(page, "/apps/kuma");
  await expect(page.getByTestId("app-versions").locator(".flow").first()).toHaveAttribute("aria-label", /1 → 2/);
});

test("a changed backup rule is put forward in the band, and changed by a job a person approves", async ({ page }) => {
  const stored = async () => (await (await page.request.get("/api/workloads/mqtt-broker/backups")).json()).policy.keep as number;
  await settled(page, "/apps/mqtt-broker");
  const before = await stored();
  const other = before === 14 ? 30 : 14;
  const keep = page.getByTestId("app-backups").getByRole("combobox", { name: "Keep" });
  const save = page.locator(".saveband").getByRole("button", { name: "Save" });
  const sent = writes(page);
  await keep.selectOption(String(other));
  expect(sent).toEqual([]);
  // The preview of the job is the one place that asks. Closed without approval, nothing changes and the draft stays.
  await save.click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.locator(".saveband")).toContainText("Not changed yet");
  await expect(keep).toHaveValue(String(other));
  expect(await stored()).toBe(before);
  await save.click();
  await approveChange(page);
  await expect(page.locator(".saveband")).toHaveCount(0);
  expect(await stored()).toBe(other);
  // Put it back for the tests that follow.
  await keep.selectOption(String(before));
  await save.click();
  await approveChange(page);
  await expect.poll(stored).toBe(before);
});

test("the draft of the backup rule holds only what was changed here", async ({ page }) => {
  // Somebody else changes another field while the draft is open; a live event makes the page look again.
  await page.addInitScript(() => {
    window.EventSource = class {
      onmessage: ((m: MessageEvent) => void) | null = null;
      private timer = window.setInterval(() => this.onmessage?.(new MessageEvent("message", { data: JSON.stringify({ type: "job" }) })), 100);
      close() { window.clearInterval(this.timer); }
    } as unknown as typeof EventSource;
  });
  let elsewhere: number | null = null;
  await page.route("**/api/workloads/mqtt-broker/backups", async (route) => {
    const data = await (await route.fetch()).json();
    if (elsewhere) data.policy.every_hours = elsewhere;
    await route.fulfill({ json: data }).catch(() => {});
  });
  const saved: unknown[] = [];
  await page.route("**/api/workloads/mqtt-broker/backup-policy", (route) => { saved.push(route.request().postDataJSON()); return route.fulfill({ json: {} }); });
  await page.goto("/#/apps/mqtt-broker");
  const backups = page.getByTestId("app-backups");
  await backups.getByRole("combobox", { name: "Keep" }).selectOption("7");
  elsewhere = 168;
  await expect(backups.getByRole("combobox", { name: "How often" })).toHaveValue("168");
  await expect(backups.getByRole("combobox", { name: "Keep" })).toHaveValue("7");
  await page.locator(".saveband").getByRole("button", { name: "Save" }).click();
  await expect.poll(() => saved).toEqual([expect.objectContaining({ every_hours: 168, keep: 7 })]);
});

test("a saved backup rule stays on the page while it is loaded again", async ({ page }) => {
  let saved = false;
  await page.route("**/api/workloads/mqtt-broker/backups", async (route) => {
    if (!saved) await route.continue(); // after the save the next answer is a long time coming
  });
  await page.route("**/api/workloads/mqtt-broker/backup-policy", (route) => { saved = true; return route.fulfill({ json: {} }); });
  await page.goto("/#/apps/mqtt-broker");
  const keep = page.getByTestId("app-backups").getByRole("combobox", { name: "Keep" });
  const before = await keep.inputValue();
  const other = before === "7" ? "30" : "7";
  await keep.selectOption(other);
  await page.locator(".saveband").getByRole("button", { name: "Save" }).click();
  await expect(page.locator(".saveband")).toHaveCount(0);
  expect(await keep.inputValue()).toBe(other);
  // The former value is a change again, not the value that holds.
  await keep.selectOption(before);
  await expect(page.locator(".saveband")).toContainText("1 change, not saved");
});

test("Backups on a tile leads to the backups of that application", async ({ page }) => {
  await settled(page, "/apps");
  const tile = page.locator('[data-testid="program-tile"][data-program="uptime-kuma"]');
  await tile.getByText("More", { exact: true }).click();
  await tile.getByRole("link", { name: "Backups" }).click();
  await expect(page.getByTestId("app-backups")).toBeInViewport();
});

test("every control of the page has a name and one id, and looking changes nothing", async ({ page }) => {
  const sent = writes(page);
  await withJobs(page);
  await settled(page, "/apps/mqtt-broker");
  const entries = await index(page);
  expect(await page.evaluate(() => window.page!.twice())).toEqual([]);
  expect(entries.filter((e) => !e.name)).toEqual([]);
  for (const id of ["apps/mqtt-broker/actions/restart", "apps/mqtt-broker/actions/remove"]) expect(entries.map((e) => e.id)).toContain(id);
  expect(sent).toEqual([]);
});

test("a job that is only running does not count as waiting for a person", async ({ page }) => {
  await page.route("**/api/workloads/mqtt-broker", async (route) => {
    const detail = await (await route.fetch()).json();
    detail.jobs = [{ ...detail.jobs[0], id: "j-run", title: "Update MQTT Broker", state: "running" }];
    await route.fulfill({ json: detail });
  });
  await settled(page, "/apps/mqtt-broker");
  const note = page.getByTestId("app-waiting");
  await expect(note.getByRole("heading", { name: "Under way" })).toBeVisible();
  await expect(note).not.toHaveAttribute("data-waits");
});

test("where what is there could not be saved, restoring without saving it is offered as a job of its own", async ({ page }) => {
  await page.route("**/api/workloads/mqtt-broker/backups", async (route) => {
    const data = await (await route.fetch()).json();
    const good = { ...data.backups.find((b: { state: string }) => b.state === "complete") };
    data.backups = [{ ...good, id: "failedsafety", kind: "before-restore", state: "failed", error: "no room" }, good];
    await route.fulfill({ json: data }).catch(() => {});
  });
  const asked: unknown[] = [];
  await page.route("**/api/workloads/mqtt-broker/actions", (route) => { asked.push(route.request().postDataJSON()); return route.abort(); });
  await page.goto("/#/apps/mqtt-broker");
  await page.getByTestId("app-backups").getByRole("button", { name: "Restore without saving first" }).click();
  await expect.poll(() => asked).toEqual([expect.objectContaining({ action: "restore", unsaved: true })]);
});
