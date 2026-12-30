import { expect, test, type Page } from "@playwright/test";
import { settled, sticksOut } from "./pages";

// "Why?": on the page of a failed job and of a sick application.
test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const now = new Date().toISOString();
const found = (more: Record<string, unknown> = {}) => ({
  target: {}, summary: "Port 3001 is already taken",
  causes: [{ kind: "port_in_use", certainty: "sure", text: "Port 3001, which Uptime Kuma needs, is already taken", next_step: "Stop what holds the port", evidence: ["F1"] }],
  facts: [{ id: "F1", text: "The step failed", at: now, href: "#/jobs/why-1" }, { id: "F2", text: "Open incident: Reboot", href: "#/" }],
  not_checked: ["Lines of logs are not repeated here."],
  ...more,
});
const job = {
  id: "why-1", title: "Install App", category: "install", target: "workload/kuma", reason: "", requested_by: "admin",
  state: "failed", steps: [{ title: "Deploy", effect: "Deploy", action: "workload.deploy", params: {}, state: "failed", error: "port is used" }],
  fingerprint: "f", approved_by: null, created_at: now, updated_at: now, not_before: null, message: "",
};

async function sick(page: Page, asked: string[]) {
  await page.route("**/api/workloads/kuma", async (route) => {
    const answer = await route.fetch();
    const body = await answer.json();
    await route.fulfill({ response: answer, json: { ...body, workload: { ...body.workload, state: "failed" } } });
  });
  await page.route("**/api/diagnose/objects/kuma*", (route) => {
    const query = new URL(route.request().url()).search;
    asked.push(query);
    return route.fulfill({ json: found(query === "?lines=1" ? { log_lines: { "kuma-app": "bind: address already in use" }, log_lines_note: "Not every secret could be read." } : { lines_available: true }) });
  });
}

test("a failed job says why, with what it rests on, on a narrow phone too", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await page.route("**/api/jobs/why-1", (route) => route.fulfill({ json: { job, events: [] } }));
  await page.route("**/api/diagnose/jobs/why-1", (route) => route.fulfill({ json: found() }));
  await settled(page, "/jobs/why-1");
  const why = page.getByTestId("diagnosis");
  await expect(why.getByRole("heading", { name: "Why did this fail?" })).toBeVisible();
  await expect(why.getByRole("heading", { name: "Not looked at" })).toBeVisible();
  // what it rests on is closed for a settled cause
  await expect(why.getByText("The step failed")).toBeHidden();
  await why.getByText("What it rests on").click();
  for (const text of ["Port 3001, which Uptime Kuma needs", "Cause certain", "Next step: Stop what holds the port", "The step failed", "Lines of logs are not repeated here."]) {
    await expect(why).toContainText(text);
  }
  await expect(why.getByRole("button", { name: "Show log lines" })).toHaveCount(0);
  await expect(why.getByRole("link", { name: "Open the application" })).toHaveAttribute("href", /apps\/kuma$/);
  expect((await sticksOut(page)).out).toEqual([]);
});

test("a sick application: the stored answer first, log lines only when asked for", async ({ page }) => {
  const asked: string[] = [];
  await sick(page, asked);
  await settled(page, "/apps/kuma");
  const why = page.getByTestId("diagnosis");
  await expect(why.getByRole("heading", { name: "What is wrong?" })).toBeVisible();
  await expect(why).toContainText("Port 3001");
  expect(asked).toContain("?live=0");
  expect(asked).not.toContain("?lines=1");
  await why.getByRole("button", { name: "Show log lines" }).press("Enter");
  await expect(why.locator("pre")).toHaveText("bind: address already in use");
  await expect(why).toContainText("Not every secret could be read.");
});

test("without a cause there is still a next step", async ({ page }) => {
  await page.route("**/api/jobs/why-1", (route) => route.fulfill({ json: { job, events: [] } }));
  await page.route("**/api/diagnose/jobs/why-1", (route) => route.fulfill({ json: found({ causes: [], summary: "No cause found.", facts: [{ id: "F1", text: "Failed before", href: "#/jobs/earlier" }] }) }));
  await settled(page, "/jobs/why-1");
  const why = page.getByTestId("diagnosis");
  await expect(why).toContainText("Next step: Look at what happened in that job");
  await expect(why.getByRole("link", { name: "Open the job" })).toHaveAttribute("href", /jobs\/earlier$/);
});

test("a slow host does not hold the page back, and its late answer moves nothing", async ({ page }) => {
  const asked: string[] = [];
  await sick(page, asked);
  let answer = () => {};
  const held = new Promise<void>((done) => { answer = done; });
  await page.route("**/api/diagnose/objects/kuma", async (route) => {
    await held;
    await route.fulfill({ json: found({ not_checked: ["a", "b", "c", "d"], causes: [], summary: "Something else now." }) });
  });
  await page.goto("/#/apps/kuma");
  const why = page.getByTestId("diagnosis");
  await expect(why).toContainText("Asking the host …");
  const below = page.getByTestId("app-flows");
  await expect(below).toBeVisible({ timeout: 4000 });
  const where = () => below.evaluate((el) => Math.round(el.getBoundingClientRect().top + window.scrollY));
  const before = await where();
  answer();
  const show = why.getByRole("button", { name: "New finding, show it" });
  await expect(show).toBeVisible();
  await expect(why).toContainText("Port 3001");
  expect(await where()).toBe(before);
  await show.press("Enter");
  await expect(why).toContainText("Something else now.");
});

test("a late answer with the same finding is not announced and moves nothing", async ({ page }) => {
  await sick(page, []);
  await page.route("**/api/diagnose/objects/kuma?live=0", (route) => route.fulfill({ json: found() }));
  let answer = () => {};
  const held = new Promise<void>((done) => { answer = done; });
  await page.route("**/api/diagnose/objects/kuma", async (route) => {
    await held;
    await route.fulfill({ json: found({ lines_available: true, not_checked: [], facts: [{ id: "F1", text: "Right now kuma-app is exited, exit code 7" }, { id: "F2", text: "Open incident: Reboot", href: "#/" }] }) });
  });
  await page.goto("/#/apps/kuma");
  const why = page.getByTestId("diagnosis");
  const below = page.getByTestId("app-flows");
  await expect(below).toBeVisible({ timeout: 4000 });
  const where = () => below.evaluate((el) => Math.round(el.getBoundingClientRect().top + window.scrollY));
  const before = await where();
  answer();
  // the lines the look brought are offered where the status stood
  await expect(why.getByRole("button", { name: "Show log lines" })).toBeVisible();
  await expect(why.getByRole("button", { name: "New finding, show it" })).toHaveCount(0);
  await why.getByText("What it rests on").click();
  await expect(why).toContainText("exit code 7");
  await why.getByText("What it rests on").click();
  expect(await where()).toBe(before);
});

test("a host that is down is not asked", async ({ page }) => {
  const asked: string[] = [];
  await sick(page, asked);
  await page.route("**/api/workloads/kuma", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    await route.fulfill({ response, json: { ...body, workload: { ...body.workload, host_down: true } } });
  });
  await settled(page, "/apps/kuma");
  await expect(page.getByTestId("diagnosis")).toContainText("Port 3001");
  expect(asked.length).toBeGreaterThan(0);
  expect(asked.every((query) => query === "?live=0")).toBe(true);
});

test("Zorec's diagnosis can be asked about more closely, with the keyboard", async ({ page }) => {
  const sent: { question: string; deeper?: boolean }[] = [];
  const answer = (more: Record<string, unknown>) => ({ text: "Port 3001 is already taken", source: "rules", model: null, provider: null, seconds: null, links: [], actions: [], ui: [], commands: [], ...more });
  await page.goto("/");
  await page.route("**/api/zorec", (route) => {
    const body = route.request().postDataJSON();
    sent.push(body);
    return route.fulfill({ json: answer(body.deeper ? { text: "Looked closer.", source: "model", model: "m" } : { deeper: true }) });
  });
  await page.getByRole("button", { name: "Ask Zorec" }).click();
  await page.locator("#zorec-q").fill("Why is Uptime Kuma broken?");
  await page.keyboard.press("Enter");
  const more = page.getByRole("button", { name: "Ask in more detail" });
  await more.press("Enter");
  await expect(page.getByText("Looked closer.")).toBeVisible();
  expect(sent.map((s) => [s.question, Boolean(s.deeper)])).toEqual([["Why is Uptime Kuma broken?", false], ["Why is Uptime Kuma broken?", true]]);
  await expect(more).toHaveCount(0);
});
