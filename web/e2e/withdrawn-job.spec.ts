import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { settled, sticksOut } from "./pages";

const german = JSON.parse(readFileSync(new URL("../../src/opstend/locales/de.json", import.meta.url), "utf8"));
const word = (lang: string, text: string): string => (lang === "de" ? german[text] : text);

// A job OpsTend withdrew says so, and why, in the list and on its own page.
test.use({ serviceWorkers: "block" });
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

const REASON = "The sandbox expired before it was approved. " + "Nothing was started and nothing needs cleaning up. ".repeat(4);
const now = new Date().toISOString();
const job = {
  id: "withdrawn-1", title: "Start sandbox demo", category: "service", target: "app/demo", reason: "", requested_by: "opstend", state: "cancelled",
  steps: [{ title: "Start the sandbox", effect: "", action: "app.start", params: {}, state: "pending" }],
  fingerprint: "f", approved_by: null, created_at: now, updated_at: now, not_before: null, message: REASON,
};

for (const lang of ["en", "de"]) {
  test.describe(lang, () => {
  test.use({ locale: lang === "de" ? "de-DE" : "en-US", viewport: { width: 375, height: 800 } });
  test("a withdrawn job shows its state and reason on a phone", async ({ page }) => {
    await page.route("**/api/jobs", (route) => route.fulfill({ json: [job] }));
    await page.route("**/api/jobs/withdrawn-1", (route) => route.fulfill({ json: { job, events: [] } }));
    await settled(page, "/jobs");
    const row = page.getByRole("listitem").filter({ hasText: "Start sandbox demo" });
    await expect(row.locator(".pill")).toHaveText(word(lang, "Withdrawn"));
    await expect(row.getByTestId("job-message")).toContainText("The sandbox expired");
    await expect(row.getByTestId("job-message")).toHaveAttribute("title", REASON);
    expect((await sticksOut(page)).out).toEqual([]);
    await row.click();
    await expect(page.locator(".job-step .pill")).toHaveText(word(lang, "Not run"));
    await expect(page.getByText("pending", { exact: true })).toHaveCount(0);
  });
  });
}
