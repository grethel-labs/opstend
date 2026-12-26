// A computer that joined after the authority was made: the page names what the authority does not
// cover and offers a new one; where computers are added, the same is said.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

const overview = {
  authority: { pem: "-----BEGIN CERTIFICATE-----\n", fingerprint: "AB:CD", until: "2031-12-25", permitted: ["10.0.0.0/24", "node-a"], scope: "fleet" },
  using: ["node-a"], nodes: ["node-a"], permitted: ["10.0.0.0/24", "node-a"], uncovered: ["node-b"], expiring: false, confirm: [] as string[], behind: [] as string[], left: [],
};

test("uncovered names are named and a new authority is offered", async ({ page }) => {
  await page.route("**/api/web-certificate/authority**", (route) => route.fulfill({ json: overview }));
  await page.goto("/#/settings?tab=api");
  const warning = page.getByTestId("web-authority-uncovered");
  await expect(warning).toContainText("node-b");
  await expect(warning).toContainText("trust the new one once");
  await expect(warning.getByRole("button", { name: "Make a new authority that covers them" })).toBeVisible();
});

test("adding a computer says what it gets from the authority", async ({ page }) => {
  await page.route("**/api/web-certificate/authority**", (route) => route.fulfill({ json: overview }));
  await page.goto("/#/infra/add?where=command");
  await expect(page.getByTestId("join-authority")).toContainText("until you make a new one");
});

test("an authority near its end and a moved computer are said, with the way to act", async ({ page }) => {
  await page.route("**/api/web-certificate/authority**", (route) => route.fulfill({ json: { ...overview, expiring: true, confirm: ["node-a"], behind: ["node-c"] } }));
  await page.goto("/#/settings?tab=api");
  await expect(page.getByTestId("web-authority-ending").getByRole("button", { name: "Replace the authority" })).toBeVisible();
  await expect(page.getByTestId("web-authority-behind")).toContainText("node-c");
  await expect(page.getByTestId("web-authority-behind").getByRole("button", { name: "Switch them now" })).toBeVisible();
  await expect(page.getByTestId("web-authority-moved")).toContainText("node-a");
  await expect(page.getByTestId("web-authority-moved").getByRole("button", { name: "Confirm the new address" })).toBeVisible();
});
