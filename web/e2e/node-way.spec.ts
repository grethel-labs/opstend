import { expect, test } from "@playwright/test";
import { settled } from "./pages";

// A node in a virtual machine the leader does not get through to (#926). The demo has none,
// so the node and the server's answer are put in.
test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

for (const [open, text] of [
  [true, "server1 does not get through to vm-kuma: a firewall on server1 keeps the way shut."],
  [false, "server1 does not get through to vm-kuma."],
] as const) {
  test(`the cluster page says who does not get through${open ? " and offers the job" : ""}`, async ({ page }) => {
    await page.route("**/api/cluster", async (route) => {
      const response = await route.fetch();
      const cluster = await response.json();
      cluster.nodes.push({ ...cluster.nodes[0], id: "node-vm-kuma", name: "vm-kuma", voter: false, labels: { role: "guest-vm" } });
      await route.fulfill({ json: cluster });
    });
    await page.route("**/api/cluster/nodes/node-vm-kuma/port", (route) => route.fulfill({ json: { text, open } }));
    await settled(page, "/cluster");
    const notice = page.getByTestId("node-way");
    await expect(notice).toContainText(text);
    await expect(notice.getByRole("button")).toHaveCount(open ? 1 : 0);
  });
}

test("the cluster page says where an ordinary node has moved to", async ({ page }) => {
  const text = "node2 now has the address 192.0.2.7: approve the job to follow it.";
  await page.route("**/api/cluster", async (route) => {
    const response = await route.fetch();
    const cluster = await response.json();
    cluster.nodes.push({ ...cluster.nodes[0], id: "node-moved", name: "node2", voter: false, labels: {} });
    await route.fulfill({ json: cluster });
  });
  await page.route("**/api/cluster/nodes/node-moved/port", (route) => route.fulfill({ json: { text, open: false } }));
  await settled(page, "/cluster");
  await expect(page.getByTestId("node-way")).toContainText(text);
});
