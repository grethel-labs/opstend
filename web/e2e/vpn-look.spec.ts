import { expect, test, type Page } from "@playwright/test";

// The VPN in the new look: the way through it is drawn, every part is an element, and who may
// reach what changes only through a job.
// What a test puts in the place of an answer must reach the page.
test.use({ serviceWorkers: "block" });
// A page may still be fetching through a route when its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const NOW = 1_800_000_000;
const VPN = {
  now: NOW, hub_name: "nuc-a", error: null,
  vpn: {
    hub_node: "n1", vip: "10.20.10.250/24", endpoint: "vpn.workshop.example:51820", subnet: "10.99.0.0/24", networks: ["10.20.10.0/24"], moved_at: null,
    peers: [
      { name: "raspi-cellar", address: "10.99.0.2", direction: "peer_dials", endpoint: null, access: "cluster", live: { endpoint: "203.0.113.9:40000", latest_handshake: NOW - 30, received: 1, sent: 1 } },
      { name: "vps-one", address: "10.99.0.3", direction: "hub_dials", endpoint: "203.0.113.20:51820", access: "network", live: null },
    ],
  },
};
type Entry = { id: string; kind: string; name: string; actions: { name: string; effect: string }[] };
const open = async (page: Page, state: unknown = VPN) => {
  await page.route("**/api/vpn", (route) => route.fulfill({ json: state }));
  await page.goto("/#/network/vpn");
  await page.locator("main section").first().waitFor();
};
const index = async (page: Page) => {
  await page.evaluate(() => window.page!.ready());
  return page.evaluate(() => window.page!.index()) as Promise<Entry[]>;
};

test("the way through the VPN is drawn, from the hosts to your network", async ({ page }) => {
  await open(page);
  const way = page.getByRole("img", { name: /^Way through the VPN/ });
  await expect(way).toHaveAccessibleName(/2 hosts.*nuc-a/);
  for (const part of ["raspi-cellar", "connected", "vps-one", "no connection", "WireGuard", "nuc-a", "10.20.10.0/24"]) await expect(way).toContainText(part);
});

test("who a host may reach is chosen, and prepared only when it changed", async ({ page }) => {
  let sent: unknown = null;
  await page.route("**/api/vpn/access", (route) => { sent = route.request().postDataJSON(); return route.fulfill({ status: 409, json: { detail: "the hub is busy" } }); });
  await open(page);
  const row = page.getByRole("row", { name: /raspi-cellar/ });
  await expect(row).toContainText("connected");
  const prepare = row.getByRole("button", { name: "Prepare" });
  await expect(prepare).toHaveCount(0);
  await page.getByRole("combobox", { name: "What raspi-cellar may reach" }).selectOption("network");
  await prepare.click();
  await expect(page.getByRole("dialog")).toContainText("the hub is busy");
  expect(sent).toEqual({ peer: "raspi-cellar", access: "network" });
});

test("the VPN page has one id for each part; choosing is a draft, preparing a change", async ({ page }) => {
  await open(page);
  await page.getByRole("combobox", { name: "What raspi-cellar may reach" }).selectOption("network");
  const found = await index(page);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  const mine = found.filter((e) => e.id.startsWith("network/vpn/"));
  const named = mine.flatMap((e) => e.actions.map((a) => `${a.name}:${a.effect}`));
  for (const action of ["select:draft", "press:change", "press:look"]) expect(named).toContain(action);
  expect(mine.filter((e) => e.kind === "row").map((e) => e.name)).toEqual(["raspi-cellar", "vps-one"]);
});

test("without a VPN the page says how one comes about and leads there", async ({ page }) => {
  await open(page, { vpn: null });
  await expect(page.locator("main")).toContainText("No VPN yet");
  await page.getByRole("link", { name: "Add an external host" }).click();
  await expect(page).toHaveURL(/#\/infra\/add\?where=external$/);
});

test("on a phone the VPN page does not scroll sideways", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await open(page);
  await page.getByRole("row", { name: /raspi-cellar/ }).waitFor();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
});

test("an address is never broken in the middle of its port", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await open(page);
  for (const text of ["203.0.113.9:40000", "203.0.113.20:51820"]) {
    const address = page.getByRole("cell").getByText(text);
    await expect(address).toBeVisible();
    expect(await address.evaluate((el) => el.getClientRects().length), text).toBe(1);
  }
});
