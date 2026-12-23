import { expect, test, type Page } from "@playwright/test";
import { approveChange, settled } from "./pages";

// Settings change by a job. The pages did not change for it: the preview opens in one place
// (`WaitingChange`), and a page says "Saved" only once the job has run. Every test puts back
// what it changed: the demo is shared with the other files.
test.use({ serviceWorkers: "block" }); // what it fetches cannot be answered by a test in every browser
const WAITS = "Not changed yet: the job waits under Jobs.";
const policy = async (page: Page) => (await page.request.get("/api/policy")).json();

async function approved(page: Page, job: { id: string; fingerprint: string }) {
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  await page.request.post(`/api/jobs/${job.id}/approve`, { headers, data: { fingerprint: job.fingerprint } });
  await expect.poll(async () => (await (await page.request.get(`/api/jobs/${job.id}`)).json()).job.state).toBe("succeeded");
}

/** What a test leaves behind goes back to how the policy was. */
async function putBack(page: Page, before: unknown) {
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  const answer = await page.request.put("/api/policy", { headers, data: before });
  if (answer.status() === 202) await approved(page, (await answer.json()).job);
}

test("a duration is typed in full, shown before it holds, and saved once approved", async ({ page }) => {
  await settled(page, "/settings?tab=automation");
  const before = await policy(page);
  const sent: number[] = [];
  page.on("request", (r) => { if (r.method() === "PUT" && r.url().endsWith("/api/policy")) sent.push(r.postDataJSON().window.duration_minutes); });
  const field = page.getByLabel("Duration (minutes)");
  const type = async (text: string) => { await field.click(); await page.keyboard.press("ControlOrMeta+a"); await page.keyboard.type(text); };
  await type("90");
  await page.keyboard.press("Escape");
  await expect(field).toHaveValue(String(before.window.duration_minutes));
  await type("120");
  expect(sent).toEqual([]);
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(`${before.window.duration_minutes} → 120`);
  expect(sent).toEqual([120]);
  await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
  expect((await policy(page)).window.duration_minutes).toBe(before.window.duration_minutes);
  await approveChange(page, "→ 120");
  await expect(page.getByText("Saved", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Duration (minutes)")).toHaveValue("120");
  await putBack(page, before);
});

test("the kill switch goes on at once; closing the preview for off leaves it on", async ({ page }) => {
  await settled(page, "/settings?tab=automation");
  const before = await policy(page);
  const paused = page.getByLabel("Automation is paused");
  await page.getByLabel("Automation is active").check();
  await expect(page.getByText("Saved", { exact: true })).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect((await policy(page)).kill_switch).toBe(true);
  await paused.click();
  await expect(page.getByRole("dialog")).toContainText("yes → no");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText(WAITS)).toBeVisible();
  await expect(paused).toBeChecked();
  expect((await policy(page)).kill_switch).toBe(true);
  await paused.click();
  await approveChange(page, "yes → no");
  await expect(page.getByLabel("Automation is active")).not.toBeChecked();
  await putBack(page, before);
});

test("notifications say Saved only once the change holds", async ({ page }) => {
  await settled(page, "/settings?tab=notifications");
  const now = async () => (await (await page.request.get("/api/notifications")).json()).topic;
  const before = await now();
  const topic = page.locator('input[name="notifications-topic"]');
  await topic.fill("a-topic-of-this-test");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("→ a-topic-of-this-test");
  // The job itself, which everybody reads, shows only the beginning; its page the whole again.
  const [waiting] = (await (await page.request.get("/api/jobs")).json()).filter((j: { state: string; title: string }) => j.state === "awaiting_approval" && j.title === "Change settings");
  expect(JSON.stringify(waiting)).not.toContain("a-topic-of-this-test");
  expect(waiting.steps[0].effect).toContain("→ a-to…");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText(WAITS)).toBeVisible();
  await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
  expect(await now()).toBe(before);
  await page.goto(`/#/jobs/${waiting.id}`);
  await expect(page.locator(".job-step")).toContainText("→ a-topic-of-this-test");
  await settled(page, "/settings?tab=notifications");
  await topic.fill("a-topic-of-this-test");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await approveChange(page, "→ a-topic-of-this-test");
  await expect(page.getByText("Saved", { exact: true })).toBeVisible();
  expect(await now()).toBe("a-topic-of-this-test");
  await topic.fill(before);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await approveChange(page, "a-topic-of-this-test →");
});

test("a job that does not end leaves the page with what holds, and the way to the job", async ({ page }) => {
  await page.clock.install();
  await settled(page, "/settings?tab=automation");
  const before = await policy(page);
  const field = page.getByLabel("Duration (minutes)");
  await field.fill("120");
  await field.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("→ 120");
  // The job never starts: the approval is answered here, and the server does not hear of it.
  let id = "";
  await page.route("**/api/jobs/*/approve", (r) => { id = r.request().url().split("/").at(-2)!; return r.fulfill({ json: { id } }); });
  await page.route("**/api/jobs/*", async (r) => {
    const { job, events } = await (await r.fetch()).json();
    return r.fulfill({ json: { job: { ...job, state: "scheduled" }, events } });
  });
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(dialog).toHaveCount(0);
  await page.clock.runFor(30_000);
  await expect(dialog).toHaveCount(0);
  await expect(async () => {
    await page.clock.runFor(5_000);
    await expect(dialog).toContainText("Approved, still running: see Jobs.", { timeout: 200 });
  }).toPass();
  await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
  await expect(field).toHaveValue(String(before.window.duration_minutes));
  await dialog.getByRole("link", { name: "To the job" }).click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${id}$`));
});

test("the whole values stand where a person approves, and never go to Zorec's model", async ({ page }) => {
  const TOPIC = "a-topic-for-people-only";
  const asked: string[] = [];
  await page.route("**/api/zorec/status", async (r) => {
    const res = await r.fetch();
    return r.fulfill({ response: res, json: { ...(await res.json()), share_typed: true } });
  });
  await page.goto("/#/jobs");
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  const made = await page.request.post("/api/settings/changes", { headers, data: { changes: { "notifications/topic": TOPIC } } });
  const job = await made.json();
  await page.route("**/api/zorec", (route) => {
    asked.push(route.request().postData() ?? "");
    return route.fulfill({ json: { text: "Look here.", source: "model", model: "m", provider: "p", seconds: 1, links: [], ui: [], actions: [{ title: "Change settings", action: "", tool: "prepare_setting", params: {}, preview: "Topic" }] } });
  });
  await page.route("**/api/zorec/prepare", (r) => r.fulfill({ json: job }));
  const ask = async () => {
    const before = asked.length;
    if (!(await page.locator("#zorec-q").isVisible())) await page.keyboard.press("Control+Shift+K");
    await page.locator("#zorec-q").fill("What is this?");
    await page.locator("#zorec-q").press("Enter");
    await expect.poll(() => asked.length).toBe(before + 1);
  };
  await settled(page, `/jobs/${job.id}`);
  await expect(page.locator(".job-step")).toContainText(TOPIC);
  await ask();
  await page.getByTestId("zorec-offer").getByRole("button").click();
  const card = page.getByTestId("zorec-job");
  await expect(card).toContainText(TOPIC);
  await ask(); // now with the card in the conversation
  expect(asked.join()).toContain(`/jobs/${job.id}`);
  expect(asked.join()).not.toContain(TOPIC);
  await settled(page, "/jobs");
  await page.locator(`[data-el="jobs/${job.id}/run"]`).click();
  await expect(page.getByTestId("start-dialog")).toContainText(TOPIC);
  await page.request.post(`/api/jobs/${job.id}/reject`, { headers, data: { reason: "" } });
});

test("where a page asks first by itself, the preview stands above its question", async ({ page }) => {
  await settled(page, "/apps");
  const part = page.getByTestId("update-default");
  const rule = part.getByRole("combobox");
  const now = async () => (await (await page.request.get("/api/apps/update-default")).json()).policy;
  const before = await now();
  const save = async (to: string) => {
    await rule.selectOption(to);
    await part.locator('[data-el="update-default/band"]').getByRole("button", { name: "Save", exact: true }).click();
    await page.getByRole("dialog", { name: "Save the update rule?" }).getByRole("button", { name: "Save", exact: true }).click();
  };
  const preview = page.getByRole("dialog", { name: "Change settings" });
  await save("off");
  await preview.getByRole("button", { name: "Cancel" }).click();
  const asking = page.getByRole("dialog", { name: "Save the update rule?" });
  await expect(asking).toContainText(WAITS);
  expect(await now()).toBe(before);
  await asking.getByRole("button", { name: "Save", exact: true }).click();
  await preview.getByRole("button", { name: "Approve and run" }).click();
  await expect(asking).toHaveCount(0);
  await expect.poll(now).toBe("off");
  await save(before);
  await preview.getByRole("button", { name: "Approve and run" }).click();
  await expect.poll(now).toBe(before);
});
