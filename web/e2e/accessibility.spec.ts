import { expect, test } from "@playwright/test";
import { answer, config } from "./config-fixtures";
import { all } from "./subscriptions-fixtures";
import { PAGES, settled, violations } from "./pages";

for (const lang of ["de", "en"] as const) {
  test.describe(`accessibility (${lang})`, () => {
    test.use({ locale: lang === "de" ? "de-DE" : "en-US" });
    for (const path of PAGES) {
      test(`${path} has no accessibility violations`, async ({ page }) => {
        await settled(page, path);
        expect(await violations(page), path).toEqual([]);
      });
    }
  });
}

test.describe("accessibility (dark)", () => {
  test.use({ locale: "de-DE", colorScheme: "dark" });
  for (const path of PAGES) {
    test(`${path} has no accessibility violations in the dark`, async ({ page }) => {
      await settled(page, path);
      await expect(page.locator("html")).not.toHaveAttribute("data-theme", "light");
      expect(await violations(page), path).toEqual([]);
    });
  }
});

// The tab Settings and secrets, with the answer of its endpoint in the contract's shape and a
// change marked, so that the band and a marked row are checked too.
for (const [lang, scheme] of [["de", "light"], ["en", "light"], ["de", "dark"]] as const) {
  test.describe(`accessibility of Settings and secrets (${lang}, ${scheme})`, () => {
    test.use({ serviceWorkers: "block", locale: lang === "de" ? "de-DE" : "en-US", colorScheme: scheme });
    test("the tab has no accessibility violations", async ({ page }) => {
      await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: config }));
      await settled(page, "/apps/mqtt-broker?tab=config");
      await page.locator('[name="cfg-log_level"]').selectOption("debug");
      await expect(page.getByTestId("cfg-band")).toBeVisible();
      expect(await violations(page)).toEqual([]);
    });
  });
}

// The page Subscriptions with a service open, so that the tiles, the holders and the dialog are checked.
for (const [lang, scheme] of [["de", "light"], ["en", "light"], ["de", "dark"]] as const) {
  test.describe(`accessibility of Subscriptions (${lang}, ${scheme})`, () => {
    test.use({ serviceWorkers: "block", locale: lang === "de" ? "de-DE" : "en-US", colorScheme: scheme });
    test("the page and a service have no accessibility violations", async ({ page }) => {
      await page.route("**/api/subscriptions", (r) => r.fulfill({ json: all() }));
      await settled(page, "/subscriptions");
      await expect(page.getByTestId("sub-steps")).toBeVisible();
      expect(await violations(page)).toEqual([]);
      await page.getByTestId("sub-tile-spotify").click();
      await expect(page.getByRole("dialog")).toBeVisible();
      expect(await violations(page)).toEqual([]);
    });
  });
}

// The section Applications on Settings → Secrets, with every state and the list of what needs a person.
for (const [lang, scheme] of [["de", "light"], ["de", "dark"]] as const) {
  test.describe(`accessibility of Applications in Secrets (${lang}, ${scheme})`, () => {
    test.use({ serviceWorkers: "block", locale: "de-DE", colorScheme: scheme });
    test("the section has no accessibility violations", async ({ page }) => {
      await page.route("**/api/secrets/applications", (r) => r.fulfill({ json: answer }));
      await settled(page, "/settings?tab=secrets");
      await expect(page.getByTestId("secrets-applications")).toBeVisible();
      expect(await violations(page)).toEqual([]);
    });
  });
}

// A bound subscription credential with what is off at the source, and the password manager's card.
for (const [lang, scheme] of [["de", "light"], ["en", "dark"]] as const) {
  test.describe(`accessibility of bindings and the password manager (${lang}, ${scheme})`, () => {
    test.use({ serviceWorkers: "block", locale: lang === "de" ? "de-DE" : "en-US", colorScheme: scheme });
    test("the bound row and the card have no accessibility violations", async ({ page }) => {
      const gone = { ...config, blocks: config.blocks.map((b) => (b.kind === "subscriptions" ? { ...b, items: b.items.map((i) => (i.subscription ? { ...i, subscription: { ...i.subscription, state: "gone" as const, found_in: "gone" as const, note: "The household's entry is gone; the application keeps its value." } } : i)) } : b)) };
      await page.route("**/api/workloads/mqtt-broker/config", (r) => r.fulfill({ json: gone }));
      await page.route("**/api/subscriptions", (r) => r.fulfill({ json: all() }));
      await settled(page, "/apps/mqtt-broker?tab=config");
      await expect(page.locator('[name="cfg-bind-tmdb"]')).toBeVisible();
      expect(await violations(page)).toEqual([]);
      await page.route("**/api/subscriptions/vault", (r) => r.fulfill({ json: { connected: false, state: "setup", organisation: "", collections: [], last_sync: null, needs_you: [] } }));
      await settled(page, "/subscriptions");
      await expect(page.getByTestId("sub-vault-card")).toBeVisible();
      expect(await violations(page)).toEqual([]);
      // A refused sign-in in the card and the head: the warning colours with their sign.
      await page.unroute("**/api/subscriptions/vault");
      await page.unroute("**/api/subscriptions");
      await page.route("**/api/subscriptions", (r) => r.fulfill({ json: { ...all(), vault: { connected: true, state: "wrong_role", last_sync: new Date().toISOString() } } }));
      await page.route("**/api/subscriptions/vault", (r) => r.fulfill({ json: { connected: true, state: "wrong_role", organisation: "OpsTend", collections: [], last_sync: new Date().toISOString(), needs_you: [] } }));
      await settled(page, "/subscriptions?s=wrong_role");
      await page.reload();
      await expect(page.getByTestId("sub-vault-state")).toHaveClass(/bad/);
      expect(await violations(page)).toEqual([]);
      // The installation with its choice of entry.
      await settled(page, "/apps/install/media-library");
      await expect(page.getByTestId("install-bind-tmdb")).toBeVisible();
      expect(await violations(page)).toEqual([]);
    });
  });
}
