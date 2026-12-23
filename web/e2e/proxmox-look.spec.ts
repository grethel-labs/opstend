// Proxmox systems in the look: each system is a box with its nodes, joining is for a person,
// and the firewall of a system prepares a job. The demo has neither two single nodes nor a
// firewall to write, so the answers of the server are played here.
import { expect, test, type Page } from "@playwright/test";
import { sticksOut, violations } from "./pages";

test.use({ serviceWorkers: "block" }); // the played answers must reach the page

const node = (id: string) => ({ id, name: id, cluster: `c-${id}`, corosync: null, quorate: null, votes: 1, nodes: [{ name: id, online: true }] });
const joined = { id: "big", name: "big", cluster: "home", corosync: "rack", quorate: false, votes: 2, guests: 3, manager: "a (active)",
  nodes: [{ name: "a", online: true }, { name: "b", online: false }], resources: [{ sid: "vm:100", requested: "started", state: "error", node: "a" }] };
const level = { kind: "cluster", name: "", label: "", enabled: true, policy_in: "DROP", policy_out: "ACCEPT", nic: false,
  rules: [{ type: "in", action: "ACCEPT", proto: "tcp", dport: "22", comment: "ssh" }] };

async function open(page: Page, systems: object[]) {
  const sent: { path: string; body: unknown }[] = [];
  const record = (path: string, json: object) => page.route(`**${path}`, (r) => {
    sent.push({ path, body: r.request().postDataJSON() });
    return r.fulfill({ json });
  });
  await page.route("**/api/proxmox", (r) => r.fulfill({ json: systems }));
  await page.route("**/api/proxmox/firewall-waiting", (r) => r.fulfill({ json: [] }));
  await page.route("**/api/proxmox/firewall-outcomes", (r) => r.fulfill({ json: [] }));
  await page.route("**/api/proxmox/firewall/*", (r) => r.fulfill({ json: { cluster: "home", aliases: {}, groups: [], gaps: [], ipsets: {}, scopes: [level] } }));
  await page.route("**/api/proxmox/firewall/home/check", (r) => r.fulfill({ json: { access: { on: true, networks: [], offers: [], left_out: [], services: [], unread: [], unheard: [], confirm: "person", confirm_held: "" } } }));
  await record("/api/proxmox/preflight", { ok: true, checks: [{ ok: true, blocking: true, text: "Both nodes run the same version." }] });
  await record("/api/proxmox/cluster", { id: "t1", kind: "proxmox-cluster", title: "Join", state: "done", steps: [], error: "", result: {} });
  await page.route("**/api/onboarding/tasks/t1", (r) => r.fulfill({ json: { id: "t1", kind: "proxmox-cluster", title: "Join", state: "done", steps: [], error: "", result: {} } }));
  await record("/api/proxmox/firewall/home/jobs", { id: "j1", title: "Change the firewall", state: "awaiting_approval", fingerprint: "f", steps: [{ title: "The preview" }] });
  await page.goto("/#/infra/clusters");
  return sent;
}

test("a cluster is a box with its nodes, and what is high available stands under it", async ({ page }) => {
  await open(page, [joined]);
  const box = page.getByRole("img", { name: /Cluster rack/ });
  await expect(box).toContainText("no quorum");
  await expect(box, "how far high availability is stays beside it").toContainText("HA needs 3 votes");
  await expect(box).toContainText("offline");
  await expect(page.locator('[data-el="pve-system-big/ha/list"]')).toContainText("vm:100");
  await expect(page.locator('[data-el="pve-firewall-home/levels"]')).toContainText("Datacenter");
});

test("joining nodes is checked first, and only a person sends the passwords", async ({ page }) => {
  const sent = await open(page, [node("a"), node("b")]);
  await page.getByRole("button", { name: "Join into an HA cluster" }).click();
  const create = page.getByRole("button", { name: "Create the cluster" });
  await page.getByLabel("Root password of a").fill("first-password");
  await page.getByLabel("Root password of b").fill("second-password");
  await expect(create, "not before the check").toBeDisabled();
  const zorec = await page.evaluate(async () => {
    await window.page!.ready();
    return window.page!.invoke("pve-join/check", "press");
  });
  expect(zorec.ok).toBe(false);
  expect(sent).toEqual([]);

  await page.getByRole("button", { name: "Check", exact: true }).click();
  await expect(page.getByTestId("preflight")).toContainText("Both nodes run the same version.");
  await create.click();
  await expect(page.getByRole("button", { name: "Done" })).toBeVisible();
  const body = { name: "homelab", founder: "a", members: ["b"], passwords: { a: "first-password", b: "second-password" } };
  expect(sent).toEqual([{ path: "/api/proxmox/preflight", body }, { path: "/api/proxmox/cluster", body }]);
});

test("a rule of the firewall is added through a preview", async ({ page }) => {
  const sent = await open(page, [joined]);
  await expect(page.locator('[data-el="pve-firewall-home/rules"]')).toContainText("1. in ACCEPT tcp port 22  # ssh");
  expect(await page.evaluate(async () => { await window.page!.ready(); return window.page!.find("pve-firewall-home/rules/0")?.name; })).toContain("1. in ACCEPT");
  // folded away: the form is not in the index, and nothing can be prepared from it unseen
  const unseen = await page.evaluate(async () => {
    await window.page!.ready();
    const ids = window.page!.index().map((e) => e.id).filter((id) => id.startsWith("pve-firewall-home/rule/"));
    return { ids, pressed: await window.page!.invoke("pve-firewall-home/rule/add", "press") };
  });
  expect(unseen).toEqual({ ids: [], pressed: { ok: false, reason: "There is no such element on this page." } });
  expect(sent).toEqual([]);
  await page.getByRole("button", { name: "Add a rule" }).click();
  await page.getByLabel("Port").fill("8006");
  await page.getByRole("button", { name: "Add the rule" }).click();
  await expect(page.getByRole("dialog")).toContainText("The preview");
  expect(sent).toEqual([{ path: "/api/proxmox/firewall/home/jobs", body: { scope: "cluster", name: "", options: {}, add_rules: [{ type: "in", action: "ACCEPT", dport: "8006" }] } }]);
});

test("the page with a cluster, its firewall and the join fits a phone and is accessible", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, [joined, node("a"), node("b")]);
  await page.getByRole("button", { name: "Join into an HA cluster" }).click();
  await page.getByRole("button", { name: "Add a rule" }).first().click();
  await expect(page.getByLabel("Root password of a")).toBeVisible();
  const { overflow, out } = await sticksOut(page);
  expect(overflow).toBeLessThanOrEqual(1);
  expect(out).toEqual([]);
  await page.evaluate(() => scrollTo(0, 0));
  expect(await violations(page)).toEqual([]);
});
