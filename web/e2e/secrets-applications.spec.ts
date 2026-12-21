// The section Applications on Settings → Secrets (docs/design-app-config.md, "The overall view"):
// totals, what needs a person on top, one row per application leading to its tab.
import { expect, test, type Page } from "@playwright/test";
import { answer } from "./config-fixtures";

test.use({ serviceWorkers: "block" });

async function open(page: Page, status = 200, body: unknown = answer) {
  await page.route("**/api/secrets/applications", (r) => r.fulfill({ status, json: body }));
  await page.goto("/#/settings?tab=secrets");
}
const section = (page: Page) => page.getByTestId("secrets-applications");

test("tiles sum up, needs you comes first, each row leads to the application's tab", async ({ page }) => {
  await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ status: 404, json: { detail: "Not Found" } }));
  await open(page);
  await expect(section(page).getByTestId("tile-applications")).toContainText("4");
  await expect(section(page).getByTestId("tile-secrets")).toContainText("13");
  await expect(section(page).getByTestId("tile-subscriptions")).toContainText("6");
  await expect(section(page).getByTestId("tile-needs")).toContainText("2");
  const needs = section(page).getByTestId("apps-needs").getByRole("listitem");
  await expect(needs).toHaveText([
    /Paperless.*Password of the mail account is required and not set\./,
    /MQTT Broker.*Spotify has no entry for the household\./,
    /MQTT Broker.*A secret of adapter version 1\.3\.0 waits\./,
  ]);
  await expect(section(page).getByTestId("apps-row-ws-tv")).toContainText("Waits for OpenBao");
  await expect(section(page).getByTestId("apps-row-jellyfin")).toContainText("Complete");
  await expect(section(page).getByTestId("apps-row-jellyfin")).toContainText("opstend/apps/jellyfin/");
  await expect(section(page).getByTestId("apps-row-paperless")).toContainText("9 settings");
  // The rows that need a person stand first.
  await expect(section(page).locator("[data-testid^=apps-row-]")).toHaveCount(4);
  await expect(section(page).locator("[data-testid^=apps-row-]").first()).toHaveAttribute("data-testid", "apps-row-paperless");
  // The section stands above Access per node, and what was there stays.
  // Each part loads on its own: look at the order once all are there.
  for (const kept of ["Where secrets are kept", "Access per node", "Access for applications outside OpsTend"]) await expect(page.getByRole("heading", { name: kept, exact: true })).toBeVisible();
  const order = await page.getByRole("heading", { level: 2 }).allTextContents();
  expect(order.indexOf("Applications")).toBeLessThan(order.indexOf("Access per node"));
  // Only those that need a person.
  await section(page).getByRole("button", { name: /Needs you/ }).click();
  await expect(section(page).locator("[data-testid^=apps-row-]")).toHaveCount(2);
  await section(page).getByRole("button", { name: /^All/ }).click();
  await expect(section(page).locator("[data-testid^=apps-row-]")).toHaveCount(4);
  await section(page).getByTestId("apps-row-mqtt-broker").getByRole("link").first().click();
  await expect(page).toHaveURL(/#\/apps\/mqtt-broker\?tab=config$/);
});

test("without the endpoint (404) the section is not there; another error is said", async ({ page }) => {
  await open(page, 404, { detail: "Not Found" });
  await expect(page.getByRole("heading", { name: "Access per node" })).toBeVisible();
  await expect(section(page)).toHaveCount(0);
  await page.unrouteAll();
  await open(page, 500, { detail: "The state could not be read." });
  await page.reload(); // the same address again does not load the page anew
  await expect(section(page).getByRole("alert")).toContainText("The state could not be read.");
});

test("no applications yet: the section says so", async ({ page }) => {
  await open(page, 200, { applications: [] });
  await expect(section(page)).toContainText("No application keeps values here yet.");
});

test("OpenBao sealed: rows with secrets wait; OpenBao's own row shows no path and is not counted as in OpenBao", async ({ page }) => {
  const sealed = {
    applications: [
      { id: "jellyfin", name: "Jellyfin", settings: 6, secrets: 2, subscriptions: 0, state: "waits", path: "opstend/apps/jellyfin/", needs: [] },
      { id: "push", name: "Push", settings: 0, secrets: 0, subscriptions: 0, state: "complete", path: "opstend/apps/push/", needs: [] },
      { id: "openbao", name: "OpenBao", settings: 1, secrets: 1, subscriptions: 0, state: "complete", path: "", needs: [] },
    ],
  };
  await open(page, 200, sealed);
  await expect(section(page).getByTestId("tile-secrets")).toContainText("2");
  await expect(section(page).getByTestId("apps-row-jellyfin")).toContainText("Waits for OpenBao");
  await expect(section(page).getByTestId("apps-row-openbao").locator("code")).toHaveCount(0);
  await expect(section(page).getByTestId("apps-row-push").locator("code")).toHaveText("opstend/apps/push/");
});
