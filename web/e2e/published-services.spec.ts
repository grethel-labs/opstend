import { expect, test } from "@playwright/test";

// The service worker would fetch past the recorded answers below.
test.use({ serviceWorkers: "block" });

// What a look in the sources found, as the API gives it. The look itself asks GitHub and
// registries, which the browser tests do not reach; its API is tested in Python.
const found = {
  checked_at: new Date().toISOString(),
  looking: false,
  enabled: true,
  gaps: [{ source: "grethel-labs", subject: "grethel-labs/storage", text: "It has no release yet." }],
  found: [
    {
      key: "grethel-labs/whoami@abc", source: "grethel-labs", kind: "github", adapter: "whoami", name: "Whoami test service",
      version: "9.0.0", description: "A newer whoami.", provides: [], repository: "https://github.com/grethel-labs/whoami",
      release: "v9.0.0", file: "opstend-adapter.yaml", file_url: "https://github.com/grethel-labs/whoami/releases/download/v9.0.0/opstend-adapter.yaml",
      sha256: "0".repeat(64), problems: [], notes: [], builtin_version: "1.0.0", newer: true, in_catalog: null,
      images: [{ service: "web", image: "ghcr.io/grethel-labs/whoami:9.0.0", pinned: `ghcr.io/grethel-labs/whoami:9.0.0@sha256:${"1".repeat(64)}`,
        signature: "verified", signer: "https://github.com/grethel-labs/whoami/.github/workflows/release.yml@refs/tags/v9.0.0",
        detail: "Signed build record verified." }],
    },
    {
      key: "grethel-labs/risky@def", source: "grethel-labs", kind: "github", adapter: "risky", name: "Risky",
      version: "1.0.0", description: "", provides: [], repository: "https://github.com/grethel-labs/risky",
      release: "v1.0.0", file: "integration/opstend/adapter.yaml", file_url: "https://github.com/grethel-labs/risky/blob/x/a.yaml",
      sha256: "2".repeat(64), problems: [{ text: "web: an adapter cannot publish to the internet; use lan or internal" }],
      notes: [], builtin_version: null, newer: false, in_catalog: null, images: [],
    },
  ],
};

test("services found in the sources are shown apart from the catalog and added only as drafts", async ({ page }) => {
  const asked: string[] = [];
  await page.route("**/api/catalog/published", (route) => route.fulfill({ json: found }));
  await page.route("**/api/catalog/published/look", (route) => { asked.push("look"); return route.fulfill({ json: { looking: true } }); });
  await page.route("**/api/catalog/published/take", (route) => {
    asked.push(route.request().postDataJSON().key);
    return route.fulfill({ json: { saved: "whoami-9-0-0" } });
  });
  await page.goto("/#/apps?tab=catalog");

  await expect(page.locator(".app-card", { hasText: "Whoami" }).getByText("Version 9.0.0 published")).toBeVisible();
  const card = page.locator("section", { has: page.getByRole("heading", { name: "New services from your sources" }) });
  const services = card.getByTestId("found-service");
  await expect(services).toHaveCount(2);
  const whoami = services.filter({ hasText: "A newer whoami." });
  await expect(whoami.getByText("Newer than the built-in version 1.0.0")).toBeVisible();
  await expect(whoami.getByText("web: Signature verified")).toBeVisible();
  const risky = services.filter({ hasText: "Risky" });
  await expect(risky.getByText(/cannot publish to the internet/)).toBeVisible();
  await expect(risky.getByRole("button", { name: "Add to the catalog as a draft" })).toHaveCount(0);

  await whoami.getByRole("button", { name: "Add to the catalog as a draft" }).click();
  await card.getByTestId("look-for-services").click();
  await expect.poll(() => asked).toEqual(["grethel-labs/whoami@abc", "look"]);

  await card.getByText("What could not be checked (1)").click();
  await expect(card.getByText(/grethel-labs\/storage: It has no release yet\./)).toBeVisible();
  await card.getByTestId("catalog-sources").locator("summary").click();
  await expect(card.getByTestId("catalog-sources").locator("input[type=checkbox]").first()).toBeChecked();
  await expect(card.getByLabel("Organisation or user")).toHaveValue("grethel-labs");
});
