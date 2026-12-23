// Adding a host and the cluster page in the new look: what is drawn, and what the phone shows.
import { expect, test } from "@playwright/test";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });

test("adding a host says where one stands, and only the pressed way asks the network", async ({ page }) => {
  const sent: string[] = [];
  page.on("request", (r) => { if (r.method() !== "GET") sent.push(new URL(r.url()).pathname); });
  await settled(page, "/infra/add");
  await expect(page.getByText("Step 1 of 4: Choose")).toBeVisible();
  await page.getByRole("button", { name: /External host/ }).click();
  await page.getByRole("textbox", { name: "Public address or name (SSH)" }).fill("vps.example.com");
  expect(sent).toEqual([]);
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByText("Step 2 of 4: Confirm identity")).toBeVisible();
  await expect.poll(() => sent).toContain("/api/onboarding/fingerprint");
});

test("each node of the cluster is a box with its roles, and its name leads to its row", async ({ page }) => {
  await settled(page, "/cluster");
  const rows = page.locator('[data-el="cluster/nodes"] tbody tr');
  const boxes = page.locator(".cluster-boxes .hostbox");
  await expect(boxes).toHaveCount(await rows.count());
  const name = await boxes.first().locator(".hostbox-head a").innerText();
  await boxes.first().locator(".hostbox-head a").click();
  await expect(page).toHaveURL(/el=cluster%2Fnodes%2F/);
  await expect(rows.filter({ hasText: name })).toBeInViewport();
});

for (const path of ["/infra/add", "/infra/add?where=lan", "/infra/add?where=command", "/cluster"])
  test(`${path} fits a phone and names every element once`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await settled(page, path);
    await expect(page.locator("#main [data-el]").first()).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    const ids = await page.locator("#main [data-el]").evaluateAll((els) => els.map((e) => e.getAttribute("data-el")));
    expect(ids.filter((id, i) => ids.indexOf(id) !== i)).toEqual([]);
  });
