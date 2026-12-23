import { expect, test } from "@playwright/test";

// Waiting jobs start now, in the next maintenance window or at a set time: one by one and
// all at once. The server is simulated so that the test fixes what the person sees.

test.use({ serviceWorkers: "block" });

const job = (id: string, title: string, state: string, not_before: string | null = null) => ({
  id, title, category: "power", target: `guest-${id}`, reason: "", requested_by: "system", state,
  steps: [{ action: "guest.power", params: {}, title: "", state: "pending", effect: `Shut down guest-${id}`, output: {} }],
  fingerprint: `fp-${id}`, approved_by: state === "scheduled" ? "policy" : null,
  created_at: "2026-12-19T10:00:00+00:00", updated_at: "2026-12-19T10:00:00+00:00", not_before, message: "",
});

async function serve(page: import("@playwright/test").Page) {
  const jobs = [
    job("a", "Shut down photos", "awaiting_approval"),
    job("b", "Patch cn-0002", "scheduled", "2099-01-04T01:00:00+00:00"),
    job("c", "Reboot switch", "awaiting_approval"),
  ];
  const sent: { path: string; body: Record<string, unknown> }[] = [];
  await page.route("**/api/jobs", (route) => route.fulfill({ json: jobs }));
  await page.route("**/api/jobs/waiting", (route) =>
    route.fulfill({
      json: {
        jobs: jobs.map((j) => ({
          id: j.id, title: j.title, target: j.target, state: j.state, not_before: j.not_before,
          fingerprint: j.fingerprint, effects: j.steps.map((s) => s.effect),
          can_start: j.id !== "c", why_not: j.id === "c" ? "Only administrators can approve this." : null,
        })),
        next_window: "2099-01-04T01:00:00+00:00", timezone: "Europe/Berlin",
      },
    }),
  );
  await page.route(/\/api\/jobs\/(start|[a-z]\/start)$/, (route) => {
    sent.push({ path: new URL(route.request().url()).pathname, body: route.request().postDataJSON() });
    const ids = (route.request().postDataJSON().jobs ?? []).map((j: { id: string }) => j.id);
    return route.fulfill({ json: ids.length ? { started: ids, skipped: [] } : jobs[0] });
  });
  return sent;
}

test("all waiting jobs are listed first and start in the window with exactly what was shown", async ({ page }) => {
  const sent = await serve(page);
  await page.goto("/#/jobs");
  await page.getByRole("button", { name: "Run all waiting jobs …" }).click();
  const dialog = page.getByRole("dialog");
  const list = dialog.getByTestId("start-list");
  await expect(list).toContainText("Shut down photos");
  await expect(list).toContainText("Shut down guest-a");
  await expect(list).toContainText("Patch cn-0002");
  await expect(list).toContainText("Only administrators can approve this.");
  await dialog.getByLabel(/In the next maintenance window/).check();
  await dialog.getByRole("button", { name: "Run", exact: true }).click();
  await expect(dialog.getByTestId("start-result")).toContainText("2 jobs started.");
  expect(sent).toEqual([{
    path: "/api/jobs/start",
    body: { when: "window", jobs: [{ id: "a", fingerprint: "fp-a" }, { id: "b", fingerprint: "fp-b" }] },
  }]);
});

test("one job starts at a set time", async ({ page }) => {
  const sent = await serve(page);
  await page.goto("/#/jobs");
  await page.getByRole("listitem").filter({ hasText: "Shut down photos" }).getByRole("button", { name: "Run …" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByTestId("start-list")).not.toContainText("Patch cn-0002");
  await dialog.getByLabel("At a set time").last().fill("2099-01-03T23:30");
  await dialog.getByRole("button", { name: "Run", exact: true }).click();
  await expect(dialog.getByTestId("start-result")).toContainText("1 job started.");
  expect(sent).toEqual([{
    path: "/api/jobs/a/start",
    body: { when: "at", at: "2099-01-03T23:30", fingerprint: "fp-a" },
  }]);
});
