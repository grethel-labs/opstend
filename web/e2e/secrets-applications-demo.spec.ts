// The section Applications on Settings → Secrets against the demo server itself, no answers set up
// by the test: the totals agree with the rows, and the applications' secrets are part of the count of
// secrets in OpenBao above them. Not all of it: other tests on the shared demo server add secrets of
// owners that are no application (a person's second factor, an integration).
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

test("the demo's applications: totals match the rows and lie within OpenBao's count, needs you leads to the tab", async ({ page }) => {
  await page.goto("/#/settings?tab=secrets");
  const section = page.getByTestId("secrets-applications");
  await expect(section).toBeVisible();
  const { rows, held } = await page.evaluate(async () => {
    const a = await (await fetch("/api/secrets/applications")).json();
    const s = await (await fetch("/api/secrets")).json();
    return { rows: a.applications as { id: string; secrets: number; path: string; state: string }[], held: s.secrets.in_openbao as number };
  });
  await expect(section.getByTestId("tile-applications")).toContainText(String(rows.length));
  const inOpenbao = rows.reduce((n, r) => n + (r.path ? r.secrets : 0), 0);
  await expect(section.getByTestId("tile-secrets")).toContainText(String(inOpenbao));
  expect(inOpenbao).toBeLessThanOrEqual(held);
  for (const r of rows.filter((x) => !x.path)) await expect(section.getByTestId(`apps-row-${r.id}`).locator("code")).toHaveCount(0);
  const needing = rows.filter((r) => r.state === "needs_you");
  await expect(section.getByTestId("tile-needs")).toContainText(String(needing.length));
  expect(needing.length).toBeGreaterThan(0);
  await section.getByTestId(`apps-row-${needing[0].id}`).getByRole("link").first().click();
  await expect(page).toHaveURL(new RegExp(`#/apps/${needing[0].id}\\?tab=config`));
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
});
