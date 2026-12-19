import { expect, test } from "@playwright/test";
import { overview } from "./shop-fixtures";

test.use({ serviceWorkers: "block" });

test.beforeEach(async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: overview }));
});

test("one tile per program in two sections, built from the overview alone", async ({ page }) => {
  await page.goto("/#/apps/shop");
  await expect(page.getByRole("heading", { name: "Applications", level: 1 })).toBeVisible();
  const installed = page.getByTestId("section-installed");
  const available = page.getByTestId("section-available");
  await expect(installed.getByTestId("program-tile")).toHaveCount(6);
  await expect(available.getByTestId("program-tile")).toHaveCount(3);
  // One AI-gateway tile, with the variant it runs; the variants are not tiles.
  const ai = installed.getByTestId("program-tile").and(page.locator('[data-program="inference"]'));
  await expect(ai).toHaveCount(1);
  await expect(ai.getByText("GPU (Vulkan)")).toBeVisible();
  await expect(page.getByText("Speech", { exact: true })).toHaveCount(1);
});

test("the update band shows one state with its sentence", async ({ page }) => {
  await page.goto("/#/apps/shop");
  const band = (id: string) => page.locator(`[data-program="${id}"]`).getByTestId("update-band");
  await expect(band("inference")).toHaveAttribute("data-state", "scheduled");
  await expect(band("vaultwarden")).toContainText("Step 3 of 6");
  await expect(band("jellyfin")).toHaveAttribute("data-state", "available");
  await expect(band("paperless")).toHaveAttribute("data-state", "taken_back");
  await expect(band("postgres")).toHaveCount(0);
});

test("system services and sandboxes are marked; a sandbox whose checks passed can be taken into operation", async ({ page }) => {
  await page.goto("/#/apps/shop");
  await expect(page.locator('[data-program="postgres"]').getByText("System service")).toBeVisible();
  const sandbox = page.locator('[data-program="whoami"]');
  await expect(sandbox.getByText(/Sandbox until/)).toBeVisible();
  await expect(sandbox.getByRole("button", { name: "Take into operation" })).toBeVisible();
});

test("search, filters with counts and categories narrow the tiles", async ({ page }) => {
  await page.goto("/#/apps/shop");
  await expect(page.getByTestId("filter-updates")).toContainText("4");
  await page.getByTestId("filter-updates").click();
  await expect(page.getByTestId("program-tile")).toHaveCount(4);
  await page.getByTestId("filter-all").click();
  await page.getByRole("searchbox", { name: "Search applications" }).fill("kuma");
  await expect(page.getByTestId("program-tile")).toHaveCount(1);
  await page.getByRole("searchbox", { name: "Search applications" }).fill("zzz nothing");
  await expect(page.getByTestId("shop-empty")).toBeVisible();
  await page.getByRole("searchbox", { name: "Search applications" }).fill("");
  await page.getByRole("button", { name: "AI", exact: true }).click();
  await expect(page.getByTestId("program-tile")).toHaveCount(2);
});

test("the status line says when it looked; Look now asks for a look", async ({ page }) => {
  const asked: string[] = [];
  await page.route("**/api/catalog/published/look", (route) => { asked.push("look"); return route.fulfill({ json: { looking: true } }); });
  await page.goto("/#/apps/shop");
  await expect(page.getByTestId("shop-status")).toContainText("3 sources");
  await page.getByRole("button", { name: "Look now" }).click();
  await expect.poll(() => asked).toEqual(["look"]);
  await expect(page.getByTestId("update-default")).toContainText("Fully automatic with Zorec");
});

test("a found service is tried by taking it into the catalog first", async ({ page }) => {
  let key = "";
  await page.route("**/api/catalog/published/take", (route) => { key = route.request().postDataJSON().key; return route.fulfill({ json: { saved: "found-svc" } }); });
  await page.goto("/#/apps/shop");
  const tile = page.locator('[data-program="found-svc"]');
  await expect(tile.getByText("Signature verified")).toBeVisible();
  await tile.getByRole("button", { name: "Try it in a sandbox" }).click();
  await expect.poll(() => key).toBe("grethel-labs/found@abc");
});

test("the page has no list of program ids in it", async ({ page }) => {
  await page.route("**/api/apps/overview", (route) => route.fulfill({ json: { ...overview, programs: [{ ...overview.programs[7], id: "brand-new", name: "Brand new" }] } }));
  await page.goto("/#/apps/shop");
  await expect(page.locator('[data-program="brand-new"]')).toBeVisible();
});
