import { expect, test } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// The page of a job keeps the lines of a preview and says who worked the job out.
test.use({ serviceWorkers: "block" });
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const LINES = ["IP sets: +management", "  + management: 10.0.0.0/24", "Rules: 2 added", "Options: policy_in DROP"];
const now = new Date().toISOString();
const job = {
  id: "lines-1", title: "Change the firewall", category: "network", target: "cluster/demo", reason: "", requested_by: "admin",
  state: "awaiting_approval", drafted_by: "zorec",
  steps: [
    { title: LINES.join("\n"), effect: LINES.join("\n"), action: "proxmox.firewall", params: {}, state: "pending" },
    { title: "Second step", effect: LINES.join("\n"), action: "proxmox.firewall", params: {}, state: "pending" },
  ],
  fingerprint: "f", approved_by: null, created_at: now, updated_at: now, not_before: null, message: "",
};

test("the lines of a preview stay apart, and the page says that Zorec prepared the job", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job, events: [] } }));
  await settled(page, "/jobs/lines-1");
  const steps = page.locator(".job-step-what");
  for (const shown of [steps.nth(0).locator("b"), steps.nth(1).locator(".job-step-effect")]) {
    expect(await shown.innerText()).toBe(LINES.join("\n"));
  }
  await expect(page.getByTestId("job-drafted")).toHaveText("Prepared by Zorec");
  expect((await sticksOut(page)).out).toEqual([]);
});

test("a job a person asked for does not claim it", async ({ page }) => {
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job: { ...job, drafted_by: "" }, events: [] } }));
  await settled(page, "/jobs/lines-1");
  await expect(page.locator(".job-step-what").first()).toBeVisible();
  await expect(page.getByTestId("job-drafted")).toHaveCount(0);
});

test("ending a running job: first what stays, then the person says so", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  const running = { ...job, state: "running", steps: [{ ...job.steps[0], state: "running" }] };
  const said: unknown[] = [];
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job: running, events: [] } }));
  await page.route("**/api/jobs/lines-1/end", (route) => {
    if (route.request().method() === "POST") said.push(route.request().postDataJSON());
    return route.fulfill({ json: route.request().method() === "POST" ? running : {
      running: ["Copy the data"], takes_back: ["Stop the application"], stays: ["Delete the old copy"], not_started: [],
      wait_seconds: 170, ended_by: "", fingerprint: "abc", how: "protected",
    } });
  });
  await settled(page, "/jobs/lines-1");
  await page.getByRole("button", { name: "End job …" }).click();
  const preview = page.getByTestId("end-preview");
  for (const text of ["Copy the data", "Stop the application", "Delete the old copy", "at the latest in 3 minutes"]) await expect(preview).toContainText(text);
  expect((await sticksOut(page)).out).toEqual([]);
  await page.getByRole("button", { name: "End it now" }).click();
  await expect.poll(() => said).toEqual([{ fingerprint: "abc" }]);
});

test("an update that jobs held up offers to end them and update", async ({ page }) => {
  const held = { ...job, state: "failed", steps: [{ ...job.steps[0], state: "failed", output: { in_the_way: ["Copy a lot"] } }] };
  const asked: string[] = [];
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job: held, events: [] } }));
  await page.route("**/api/jobs/lines-1/update-anyway", (route) => {
    asked.push(route.request().method());
    return route.fulfill({ json: { ...job, id: "lines-2" } });
  });
  await page.route("**/api/jobs/lines-2", (route) => route.fulfill({ json: { job: { ...job, id: "lines-2" }, events: [] } }));
  await settled(page, "/jobs/lines-1");
  await page.getByRole("button", { name: "Update anyway …" }).click();
  await expect(page).toHaveURL(/jobs\/lines-2/);
  expect(asked).toEqual(["POST"]);
});

test("a restart that waits or was refused offers to restart without waiting", async ({ page }) => {
  const reboot = { title: "Reboot box", effect: "Reboot box", action: "host.reboot", params: { host: "h" } };
  const cases = [
    { state: "scheduled", message: "Waits for another job", waits: true, steps: [{ ...reboot, state: "pending" }], offered: true },
    { state: "failed", message: "", steps: [{ ...reboot, state: "failed", output: { refused_by_computer: true } }], offered: true },
    { state: "failed", message: "", steps: [{ ...reboot, state: "failed", output: {} }], offered: false },
    { state: "scheduled", message: "Waits for the maintenance window", steps: [{ ...reboot, state: "pending" }], offered: false },
  ];
  const asked: string[] = [];
  let shown = cases[0];
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job: { ...job, ...shown }, events: [], waits_for_computer: Boolean(shown.waits) } }));
  await page.route("**/api/jobs/lines-1/restart-anyway", (route) => {
    asked.push(route.request().method());
    return route.fulfill({ json: { ...job, id: "lines-2" } });
  });
  await page.route("**/api/jobs/lines-2", (route) => route.fulfill({ json: { job: { ...job, id: "lines-2" }, events: [] } }));
  const button = page.getByRole("button", { name: "Restart anyway …" });
  for (const each of cases) {
    shown = each;
    // Loaded anew: going to the address the page is on already would show the case before.
    await page.reload();
    await settled(page, "/jobs/lines-1");
    await expect(button).toHaveCount(each.offered ? 1 : 0);
  }
  shown = cases[0];
  await page.setViewportSize({ width: 375, height: 800 });
  await page.reload();
  await settled(page, "/jobs/lines-1");
  // The frame follows a new width a moment later; before that it has the desktop's columns.
  await expect(page.locator('.shell[data-room="bar"]')).toBeVisible();
  expect((await sticksOut(page)).out).toEqual([]);
  await button.click();
  await expect(page).toHaveURL(/jobs\/lines-2/);
  expect(asked).toEqual(["POST"]);
});

test("a job held by a command from before a restart is freed only after a warning", async ({ page }) => {
  const running = { ...job, state: "running", ended_by: "anna", steps: [{ ...job.steps[0], state: "running" }] };
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job: running, events: [] } }));
  await page.route("**/api/jobs/lines-1/end", (route) => route.fulfill({ json: {
    running: ["Copy the data"], takes_back: [], stays: [], not_started: [],
    wait_seconds: 170, ended_by: "anna", fingerprint: "abc", how: "leftover",
  } }));
  await settled(page, "/jobs/lines-1");
  await page.getByRole("button", { name: "End job …" }).click();
  const preview = page.getByTestId("end-preview");
  await expect(preview).toContainText("may still be running on a machine");
  await expect(preview).toContainText("Ending it again frees the target now.");
  await expect(preview).not.toContainText("stops the taking back");
  await expect(page.getByRole("button", { name: "Free the target anyway" })).toBeVisible();
});


test("on a phone, that Zorec proposed a job is seen without scrolling", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 700 });
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job, events: [] } }));
  await settled(page, "/jobs/lines-1");
  await expect(page.getByTestId("job-drafted")).toBeInViewport({ ratio: 1 });
});

test("a host update refused because applications came offers to prepare it again", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  const patch = { title: "Update", effect: "Update", action: "host.patch", params: { host: "linux:a" }, state: "pending" };
  const refused = { ...job, state: "failed", steps: [{ ...patch, action: "host.update_snapshot", state: "failed", output: { apps_came: ["blog"] } }, patch] };
  let shown: unknown = refused;
  let open: unknown[] = [];
  const asked: unknown[] = [];
  await page.route("**/api/jobs/lines-1", (route) => route.fulfill({ json: { job: shown, events: [] } }));
  await page.route("**/api/jobs?open=true", (route) => route.fulfill({ json: open }));
  await page.route("**/api/rollouts", (route) => {
    asked.push(route.request().postDataJSON());
    return route.fulfill({ json: { ...job, id: "lines-2" } });
  });
  await page.route("**/api/jobs/lines-2", (route) => route.fulfill({ json: { job: { ...job, id: "lines-2" }, events: [] } }));
  const button = page.getByRole("button", { name: "Prepare the update again" });

  // An older node says nothing about what came; a rollout under way is not doubled.
  for (const [each, waiting] of [[{ ...refused, steps: [{ ...patch, state: "failed", output: {} }] }, []], [refused, [{ ...job, id: "other", steps: [patch] }]]] as const) {
    shown = each;
    open = [...waiting];
    await page.goto("about:blank");
    await settled(page, "/jobs/lines-1");
    await expect(button).toHaveCount(0);
  }

  open = [];
  await page.goto("about:blank");
  await settled(page, "/jobs/lines-1");
  expect((await sticksOut(page)).out).toEqual([]);
  await button.click();
  await expect(page).toHaveURL(/jobs\/lines-2/);
  expect(asked).toEqual([{ targets: ["linux:a"] }]);
});

test("a refusal while the application is moved leads to the job that holds it", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  const holding = { ...job, id: "move-1", state: "running", target: "workload/kuma", steps: [{ title: "Move", effect: "Move", action: "workload.move", params: { workload: "kuma" }, state: "running" }] };
  let jobs: unknown[] = [];
  await page.route("**/api/workloads/kuma", async (route) => {
    const json = await (await route.fetch()).json();
    await route.fulfill({ json: { ...json, jobs } });
  });
  await page.route("**/api/workloads/kuma/actions", (route) => route.fulfill({ status: 409, json: { detail: "The application is being moved right now." } }));
  const link = page.getByRole("link", { name: "To the job" });
  for (const [each, offered] of [[[{ ...holding, steps: [{ ...holding.steps[0], action: "workload.backup" }] }], 0], [[holding], 1]] as const) {
    jobs = [...each];
    await page.goto("about:blank");
    await settled(page, "/apps/kuma");
    await page.getByRole("button", { name: "Restart" }).click();
    await expect(page.getByRole("dialog")).toContainText("being moved");
    await expect(link).toHaveCount(offered);
  }
});
