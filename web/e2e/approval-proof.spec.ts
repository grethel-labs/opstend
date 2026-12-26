// A job that asks for a proof (issue #761): the page of the job shows the fields, only a
// person fills them in, and they go with the approval.
import { expect, test } from "@playwright/test";
import type { Job } from "../src/api";
import { settled } from "./pages";

declare const page: NonNullable<Window["page"]>; // in the browser

test.use({ serviceWorkers: "block" });

const SHA = "ab".repeat(32);
const step = (asks: string, shown = "") => ({
  action: "settings.connect", params: { asks, shown }, title: `Change ${asks}`, state: "pending",
  effect: `Change ${asks}`, error: null, started_at: null, finished_at: null,
});
const job: Partial<Job> = {
  id: "job-proof", title: "Change settings", category: "deploy", target: "settings", state: "awaiting_approval",
  requested_by: "zorec", created_at: "2026-12-26T10:00:00Z", updated_at: "2026-12-26T10:00:00Z", fingerprint: "f".repeat(16),
  steps: [step("password"), step("fingerprint", SHA), step("key")], message: "", reason: "",
};

test("the approval sends what the person proved", async ({ page: tab }) => {
  let sent: Record<string, unknown> | null = null;
  await tab.route("**/api/jobs/job-proof", (r) => r.fulfill({ json: { job, events: [] } }));
  await tab.route("**/api/jobs/job-proof/approve", (r) => { sent = r.request().postDataJSON(); return r.fulfill({ json: job }); });
  await settled(tab, "/jobs/job-proof");
  await expect(tab.getByText("AB:AB:AB:AB")).toBeVisible();
  for (const id of ["decide/proof/password", "decide/proof/key"])
    expect(await tab.evaluate((id) => page.invoke(id, "type-secret", "x"), id)).toMatchObject({ ok: false });
  expect(await tab.evaluate(() => page.invoke("decide/proof/compared", "set", true))).toMatchObject({ ok: false });
  await tab.locator('[name="approval-password"]').fill("my own password");
  await tab.locator('[name="service-key"]').fill("the key of the service");
  await tab.getByLabel("I compared it with one from a source I trust").check();
  await tab.locator('[data-el="decide/approve"]').click();
  await expect.poll(() => sent).toEqual({ fingerprint: "f".repeat(16), password: "my own password", key: "the key of the service", compared: SHA });
});
