// A grant of an area that is closed for nodes (services/, subscriptions/) stays on the page
// as "no longer given" with the reason, and can be taken away like any other.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

const access = {
  state: { ready: true },
  nodes: [{
    node: "node-a", name: "node-a", external: false, applications: [],
    grants: [
      { node: "node-a", area: "services/", access: "read", reason: "old", by: "ada", at: 1, closed: true },
      { node: "node-a", area: "shared/backup/", access: "read", reason: "", by: "ada", at: 2, closed: false },
    ],
  }],
};

test("an old grant of services/ shows as no longer given, the others do not", async ({ page }) => {
  await page.route("**/api/secrets/access", (r) => r.fulfill({ json: access }));
  await page.goto("/#/settings?tab=secrets");
  const row = page.getByRole("row", { name: /node-a/ });
  const old = row.locator(".row", { hasText: "services/" });
  await expect(old).toContainText("no longer given");
  await expect(old).toContainText("Only OpsTend reads the secrets of services");
  await expect(old.getByRole("button", { name: /Take services\/ away from node-a/ })).toBeVisible();
  await expect(row.locator(".row", { hasText: "shared/backup/" })).not.toContainText("no longer given");
});
