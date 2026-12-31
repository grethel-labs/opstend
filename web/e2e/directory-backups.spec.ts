// The Directory's section on System services: when its backups last reached a place outside the
// fleet, and the choice of a copy to start a new VM from. The demo holds no such records, so the
// one answer they come from is put in.
import { expect, test } from "@playwright/test";
import { sticksOut } from "./look-rules";
import { settled } from "./pages";

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const servers = [{ node: "nuc-a", name: "nuc-a", bridges: [{ name: "vmbr0", address: "10.10.1.5/24" }] }];
const none = { vm: null, servers, admin_password: false, backups: [], outside: { data: null, full: null }, whole: [], last_whole: null };
const vm = { server: "nuc-a", vmid: 9301, fqdn: "ipa01.ipa.home.arpa", address: "10.10.1.20", node: "ipa01" };

for (const width of [1280, 375]) {
  test(`when the Directory was last outside the fleet, and never (${width} px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await page.route("**/api/directory/vm", (route) => route.fulfill({
      json: { ...none, vm, outside: { data: "2026-12-30T02:10:00+00:00", full: null }, last_whole: { at: "2026-12-28T02:30:00+00:00", image: true } },
    }));
    await settled(page, "/apps/system");
    const line = page.getByTestId("directory-outside");
    await expect(line).toContainText("2026");
    await expect(line).toContainText("whole state never");
    await expect(page.getByTestId("directory-image")).toContainText("holds the image of FreeIPA");
    expect(await sticksOut(page)).toEqual({ out: [], overflow: 0 });
  });

  test(`a new VM can start from a copy of the whole state (${width} px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    const sent: Record<string, unknown>[] = [];
    await page.route("**/api/directory/vm", (route) => {
      if (route.request().method() === "POST") {
        sent.push(route.request().postDataJSON());
        return route.fulfill({ status: 409, json: { detail: "stopped here" } });
      }
      return route.fulfill({ json: { ...none, whole: [{ id: "f".repeat(16), created_at: "2026-12-28T02:30:00+00:00" }] } });
    });
    await settled(page, "/apps/system");
    await page.getByText("Run the Directory in its own VM").click();
    const from = page.getByLabel("Start from");
    await expect(from).toBeVisible();
    await expect(page.getByText("Then take in the newest data backup")).toHaveCount(0);
    await from.selectOption("f".repeat(16));
    await expect(page.getByLabel("Then take in the newest data backup made after it")).toBeChecked();
    expect(await sticksOut(page)).toEqual({ out: [], overflow: 0 });
    await page.getByLabel(/Address with prefix/).fill("10.10.1.20/24");
    await page.getByLabel(/Gateway/).fill("10.10.1.1");
    await page.locator('[data-el="directory/vm/preview"]').click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toMatchObject({ restore: "f".repeat(16), newer_data: true });
  });
}
