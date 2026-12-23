import { expect, test, type Locator, type Page } from "@playwright/test";
import { sticksOut, violations } from "./pages";

// Who keeps access to the Proxmox hosts (#713): the step before the first enabling of the
// firewall, and the same list while it is on. The demo has no Proxmox firewall to write, so
// the answers of the server are played here; what they say is tested in
// tests/test_proxmox_firewall_access.py.

test.use({ serviceWorkers: "block" }); // the played answers must reach the page

type Body = { scope: string; name?: string; options?: Record<string, unknown>; management?: string[]; management_remove?: string[] };
const net = (network: string, why: string, more = {}) => ({ network, why, kind: "person", listed: true, named: false, yours: false, public: false, ...more });
/** What stands in the row of a network. */
const row = (list: Locator, network: string) => list.getByRole("listitem").filter({ hasText: network });
const TRUSTED = net("10.80.0.0/16", "trusted: signed in to OpsTend", { yours: true });
const OWN = net("192.0.2.2/32", "", { kind: "opstend" });

async function proxmox(page: Page, on: boolean, node = false) {
  const asked: Body[] = [];
  const jobs: Body[] = [];
  await page.route("**/api/proxmox", (r) => r.fulfill({ json: [{ id: "pve", name: "pve", cluster: "home", corosync: null, quorate: null, votes: 1, nodes: [{ name: "cn-1", online: true }] }] }));
  await page.route("**/api/proxmox/firewall/home", (r) => r.fulfill({ json: {
    cluster: "home", aliases: {}, groups: [], gaps: [], ipsets: on ? { "opstend-management": ["10.80.0.0/16"] } : {},
    scopes: [
      { kind: "cluster", name: "", label: "", enabled: on, policy_in: "DROP", policy_out: "ACCEPT", nic: false, rules: [] },
      { kind: "node", name: "cn-1", label: "cn-1", enabled: !node, policy_in: "DROP", policy_out: "ACCEPT", nic: false, rules: [] },
    ],
  } }));
  await page.route("**/api/proxmox/firewall/home/check", async (r) => {
    const body = r.request().postDataJSON() as Body;
    asked.push(body);
    const named = body.management ?? [];
    if (named.includes("10.0.0.999")) return r.fulfill({ status: 422, json: { detail: "10.0.0.999 is not an address or network." } });
    if (body.management_remove?.includes("10.80.0.0/16")) return r.fulfill({ status: 422, json: { detail: "You work from 10.80.1.5 now." } });
    const guest = { network: "10.70.0.0/16", name: "guest", why: "guest: signed in over SSH", seen: "2026-12-20T10:00:00Z", source: "", isolated: false };
    const cameras = { network: "10.30.0.0/24", name: "cameras", why: "", seen: null, source: "Console", isolated: true };
    return r.fulfill({ json: { cluster: "home", effect: "", access: {
      on: on || body.options?.enable === 1,
      networks: [TRUSTED, OWN, ...(on ? [net("10.60.0.0/16", "office")] : []).filter((n) => !body.management_remove?.includes(n.network)), ...named.map((n) => net(n.replace("10.50.0.7", "10.50.0.0"), "named by anna", { named: true }))],
      offers: (on ? [guest, cameras] : [cameras]).filter((o) => !named.includes(o.network)),
      left_out: ["203.0.113.9/32"], services: body.options ? [{ port: "tcp/8096", what: "jellyfin", networks: [] }] : [], unread: [], unheard: on ? [] : ["cn-2"],
    } } });
  });
  await page.route("**/api/proxmox/firewall/home/jobs", (r) => {
    jobs.push(r.request().postDataJSON() as Body);
    return r.fulfill({ json: { id: "j1", title: "Change the Proxmox datacenter firewall", state: "awaiting_approval", steps: [{ title: "The preview" }], fingerprint: "f" } });
  });
  await page.goto("/#/infra/clusters");
  return { asked, jobs };
}

test("before the first enabling a person sees who keeps access and names more networks", async ({ page }) => {
  const { jobs } = await proxmox(page, false);
  await page.getByRole("button", { name: "Turn on safely" }).click();
  const step = page.getByTestId("who-keeps-access");
  await expect(step.getByText("trusted: signed in to OpsTend · you work from here")).toBeVisible();
  await expect(step.getByText("OpsTend does not know the networks your router hands out")).toBeVisible();
  await expect(step.getByTestId("access-left-out")).toContainText("203.0.113.9/32");
  await expect(step.getByTestId("access-unheard")).toContainText("who signed in to OpsTend on cn-2");
  expect(jobs, "no job before the person saw the list").toEqual([]);

  const field = step.getByLabel("Address or network");
  await field.fill("10.0.0.999");
  await field.press("Enter");
  await expect(step.getByRole("alert")).toHaveText("10.0.0.999 is not an address or network.");
  await field.fill("10.50.0.7/24");
  await expect(step.getByRole("button", { name: "Preview" }), "what was typed is not lost in silence").toBeDisabled();
  await field.press("Enter");
  await expect(step.getByText("named by anna")).toBeVisible();
  await expect(field).toHaveValue("");

  await step.getByText("Networks without access (1)").click();
  await expect(step.getByTestId("access-offers")).toContainText("isolated network");
  await row(step, "10.30.0.0/24").getByRole("button", { name: "Add" }).click();
  await row(step, "10.30.0.0/24").getByRole("button", { name: "Do not add" }).click();
  await expect(row(step, "10.30.0.0/24").getByRole("button", { name: "Do not add" })).toHaveCount(0);
  await step.getByText("What the hosts serve besides, and stays open (1)").click();
  await expect(step.getByTestId("access-services")).toContainText("jellyfin");

  await step.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("dialog")).toContainText("The preview");
  expect(jobs).toEqual([{ scope: "cluster", name: "", options: { enable: 1 }, management: ["10.50.0.0/24"], management_remove: [] }]);
});

test("while the firewall is on, networks are added and taken out in one job", async ({ page }) => {
  const { jobs } = await proxmox(page, true);
  const list = page.getByTestId("who-keeps-access");
  await expect(list.getByRole("button", { name: "Preview" })).toHaveCount(0);
  await expect(row(list, "192.0.2.2/32").getByRole("button"), "OpsTend's own way stays").toHaveCount(0);
  await expect(list.getByTestId("access-offers")).toContainText("guest: signed in over SSH, last");
  await row(list, "10.80.0.0/16").getByRole("button", { name: "Take out" }).click();
  await expect(list.getByRole("alert")).toHaveText("You work from 10.80.1.5 now.");
  await row(list, "10.70.0.0/16").getByRole("button", { name: "Add" }).click();
  await row(list, "10.60.0.0/16").getByRole("button", { name: "Take out" }).click();
  await expect(list.getByTestId("access-leaving")).toContainText("10.60.0.0/16");
  await list.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("dialog")).toContainText("The preview");
  expect(jobs).toEqual([{ scope: "cluster", management: ["10.70.0.0/16"], management_remove: ["10.60.0.0/16"] }]);
});

test("a node leads to the list of the datacenter", async ({ page }) => {
  await proxmox(page, true, true);
  await page.getByLabel("Level").selectOption("node:cn-1");
  await page.getByLabel("Firewall", { exact: true }).selectOption("1");
  await page.getByRole("button", { name: "Preview" }).click();
  const step = page.getByTestId("who-keeps-access").first();
  await expect(step).toContainText("A node takes its networks from the datacenter.");
  await expect(step.getByLabel("Address or network")).toHaveCount(0);
  await step.getByRole("button", { name: "Go to the list of the datacenter" }).click();
  await expect(page.getByTestId("who-keeps-access").nth(1).getByLabel("Address or network")).toBeInViewport();
});

for (const on of [false, true]) {
  test(`the list fits a phone and is accessible (firewall ${on ? "on" : "off"})`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await proxmox(page, on);
    if (!on) await page.getByRole("button", { name: "Turn on safely" }).click();
    await expect(page.getByTestId("who-keeps-access")).toContainText("10.80.0.0/16");
    const { overflow, out } = await sticksOut(page);
    expect(overflow).toBeLessThanOrEqual(1);
    expect(out).toEqual([]);
    // From the top: opening the step scrolls to it and leaves an old field half under the bar.
    await page.evaluate(() => scrollTo(0, 0));
    expect(await violations(page)).toEqual([]);
  });
}
