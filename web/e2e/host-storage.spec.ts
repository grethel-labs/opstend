// A machine's page shows how its disks are divided: which block lies on which, how much of each
// is written, assigned and free, in words as well as in the bar. Read only when asked for.
import { expect, test } from "@playwright/test";
import { contrast, sticksOut } from "./look-rules";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

for (const width of [1280, 320]) {
  test(`the disks of a machine are shown as blocks on one another (${width} px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    const asked: string[] = [];
    page.on("request", (r) => r.url().includes("/storage") && r.url().includes("/api/hosts/") && asked.push(r.url()));
    await settled(page, "/hosts/linux:nuc-a");
    const storage = page.locator('[data-el="host/storage"]');
    await expect(storage).toBeVisible();
    expect(asked).toEqual([]);
    await page.locator('[data-el="host/storage/show"]').click();
    const blocks = storage.locator('[data-el="host/storage/blocks"]');
    // The list is nested as the blocks lie on one another.
    await expect(blocks.locator("li li li li li")).toContainText(["vm-101-disk-0", "vm-102-disk-0"]);
    await expect(blocks).toContainText("Volume group");
    await expect(blocks).toContainText("Written: 289 GiB");
    await expect(blocks).toContainText("Handed out to volumes, more than it holds: 838 GiB");
    await expect(blocks).toContainText("Not assigned: 185 GiB");
    await expect(blocks).toContainText("Little space left");
    await expect(blocks).toContainText("Holds: system, apps, OpsTend");
    await expect(blocks).toContainText("Disk of media (101)");
    expect(await sticksOut(page)).toEqual({ out: [], overflow: 0 });
    expect(await contrast(page)).toEqual([]);
  });
}

test("what could not be read is said, and never shown as nothing", async ({ page }) => {
  await page.route("**/api/hosts/*/storage", (route) => route.fulfill({
    json: {
      known: true, format: 1, truncated: true, unknown: [{ source: "zfs" }],
      nodes: [
        { id: 0, kind: "disk", name: "sdb", on: [], size: 2e12, used: null, assigned: null, level: null },
        { id: 1, kind: "disk", name: "sdc", on: [], size: 2e12, used: null, assigned: null, level: null },
        { id: 2, kind: "pool", name: "tank", on: [0, 1], size: null, used: null, assigned: null, health: "SUSPENDED", level: null },
      ],
    },
  }));
  await settled(page, "/hosts/linux:nuc-a");
  await page.locator('[data-el="host/storage/show"]').click();
  const storage = page.locator('[data-el="host/storage"]');
  await expect(storage).toContainText("Not known: ZFS did not answer.");
  await expect(storage).toContainText("Not everything is listed");
  await expect(storage).toContainText("Size: not known");
  await expect(storage).toContainText("State: SUSPENDED");
  // A pool over two disks stands once and says where else it lies.
  await expect(storage.getByText("tank", { exact: true })).toHaveCount(1);
  await expect(storage).toContainText("Also lies on: sdc");
  await expect(storage.locator(".storage-bar")).toHaveCount(0);
});

test("a machine that cannot be asked says so", async ({ page }) => {
  await page.route("**/api/hosts/*/storage", (route) => route.fulfill({ json: { known: false, reason: "Not known: an older version." } }));
  await settled(page, "/hosts/linux:nuc-a");
  await page.locator('[data-el="host/storage/show"]').click();
  await expect(page.locator('[data-el="host/storage"]')).toContainText("Not known: an older version.");
});
