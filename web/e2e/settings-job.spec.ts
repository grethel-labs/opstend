import { expect, test, type Page } from "@playwright/test";
import { approveChange, settled } from "./pages";

// Settings change by a job. The pages did not change for it: the preview opens in one place
// (`WaitingChange`), and a page says "Saved" only once the job has run. Every test puts back
// what it changed: the demo is shared with the other files.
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
  await expect(page.getByRole("dialog")).toContainText("→ a-to…");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText(WAITS)).toBeVisible();
  await expect(page.getByText("Saved", { exact: true })).toHaveCount(0);
  expect(await now()).toBe(before);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await approveChange(page, "→ a-to…");
  await expect(page.getByText("Saved", { exact: true })).toBeVisible();
  expect(await now()).toBe("a-topic-of-this-test");
  await topic.fill(before);
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await approveChange(page, "a-to… →");
});
