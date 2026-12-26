import { expect, test } from "@playwright/test";
import { settled } from "./pages";

// What a ufw keeps from an application (#944). The demo has no ufw, so the server's answer is put in.

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

for (const [open, closed] of [
  [true, "ufw on server1 keeps Kuma shut in."],
  [false, "A ufw rule of your own on server1 keeps this closed for Kuma: 3001/tcp."],
] as const) {
  test(`the notice offers the job ${open ? "where there is something to open" : "only where there is something to open"}`, async ({ page }) => {
    await page.route("**/api/workloads/kuma/firewall", (route) => route.fulfill({ json: { closed, open, host: "linux:solo" } }));
    await settled(page, "/apps/kuma");
    const notice = page.getByTestId("app-firewall");
    await expect(notice).toContainText(closed);
    await expect(notice.getByRole("button")).toHaveCount(open ? 1 : 0);
  });
}
