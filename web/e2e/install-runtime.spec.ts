import { expect, test, type Page } from "@playwright/test";
import { settled } from "./pages";

// What the installation asks depends on what the chosen way to run it can do, and a proposal
// to move goes where the server says. The demo offers only some ways, so its answers are
// completed here.

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

type Body = Record<string, unknown>;
type Answer = (asked: Body, body: Body) => Body | string;
const ALL = { podman: "", "proxmox-lxc": "", "proxmox-vm": "", "libvirt-vm": "" };
const address = (page: Page) => page.locator('[name="vm-address"]');
const gateway = (page: Page) => page.locator('[name="vm-gateway"]');
const runs = (page: Page, runtime: string) => page.locator(`input[name="runtime"][value="${runtime}"]`);

/** Every way is offered; `answer` changes what the server says, a text is a refusal. Returns
 *  what was asked, the newest last. */
async function offered(page: Page, answer: Answer = () => ({})): Promise<Body[]> {
  const asked: Body[] = [];
  await page.route("**/api/workloads/preview", async (route) => {
    const request = route.request().postDataJSON() as Body;
    asked.push(request);
    // The demo cannot run it any other way: it is asked for the default one.
    const plain = Object.fromEntries(Object.entries(request).filter(([key]) => !["runtime", "address", "gateway"].includes(key)));
    const response = await route.fetch({ postData: JSON.stringify(plain) });
    const body = { ...(await response.json()), runtimes: ALL, runtime: request.runtime ?? "", problems: [] } as Body;
    const changed = answer(request, body);
    if (typeof changed === "string") return route.fulfill({ status: 422, json: { detail: changed } });
    return route.fulfill({ response, json: { ...body, ...changed } });
  });
  return asked;
}

async function toWhere(page: Page, short: string) {
  await page.goto("/#/apps/install/whoami");
  await page.locator('[name="app-id"]').fill(short);
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
}

test("a proposal goes where the server says, or is declined", async ({ page }) => {
  const offer = { workload: "kuma", name: "Kuma", host: "h", to: "proxmox-lxc", order: 1, stateless: true, text: "Moving it is quick." };
  await page.route("**/api/relocation", (route) => route.fulfill({ json: { offers: [offer] } }));
  const sent: [string, unknown][] = [];
  await page.route("**/api/workloads/kuma/relocate{,/decline}", (route) => {
    sent.push([new URL(route.request().url()).pathname, route.request().postDataJSON()]);
    return route.fulfill({ status: 409, json: { detail: "Not on the demo." } });
  });
  await settled(page, "/apps");
  const row = page.getByTestId("relocation-offers").getByRole("listitem");
  await row.getByRole("button", { name: "Create preview" }).click();
  await expect.poll(() => sent).toEqual([["/api/workloads/kuma/relocate", { runtime: "proxmox-lxc" }]]);
  await row.getByRole("button", { name: "Not now" }).click();
  await expect.poll(() => sent.slice(1)).toEqual([["/api/workloads/kuma/relocate/decline", { declined: true }]]);
});

test("only a machine with an address of its own is asked for one", async ({ page }) => {
  let byItself = "";
  await offered(page, (asked) => ({ runtime: asked.runtime ?? byItself }));
  await toWhere(page, "whoami-address");
  await expect(runs(page, "podman")).toBeChecked();
  await expect(address(page)).toHaveCount(0);
  for (const runtime of ["proxmox-lxc", "proxmox-vm", "libvirt-vm", "podman"]) {
    await runs(page, runtime).check();
    await expect(address(page)).toHaveCount(runtime === "proxmox-vm" ? 1 : 0);
    await expect(gateway(page)).toHaveCount(0); // it goes with an address
  }
  await runs(page, "proxmox-vm").check();
  await address(page).fill("192.0.2.50/24");
  await expect(gateway(page)).toBeVisible();

  // Nobody chose, and the server takes the machine by itself.
  byItself = "proxmox-vm";
  await page.reload();
  await toWhere(page, "whoami-default");
  await expect(runs(page, "proxmox-vm")).toBeChecked();
  await expect(address(page)).toBeVisible();
});

test("on a phone, what was typed stays through a refusal and another choice, and goes along only where it counts", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const asked = await offered(page, (request) => (request.address === "192.0.2." ? "That is no address." : {}));
  await toWhere(page, "whoami-typed");
  await runs(page, "proxmox-vm").check();
  await address(page).fill("192.0.2.");
  await expect(page.getByTestId("preview-refused")).toHaveText("That is no address.");
  await expect(address(page)).toHaveValue("192.0.2."); // still there to be corrected
  await address(page).fill("192.0.2.50/24");
  await gateway(page).fill("192.0.2.1");
  const typed = { runtime: "proxmox-vm", address: "192.0.2.50/24", gateway: "192.0.2.1" };
  await expect.poll(() => asked.at(-1)).toMatchObject(typed);

  await runs(page, "podman").check();
  await expect(address(page)).toHaveCount(0);
  await expect.poll(() => asked.at(-1)?.runtime).toBe("podman");
  expect(asked.at(-1)).not.toHaveProperty("address");
  expect(asked.at(-1)).not.toHaveProperty("gateway");

  await runs(page, "proxmox-vm").check();
  await expect(address(page)).toHaveValue("192.0.2.50/24");
  await expect(gateway(page)).toHaveValue("192.0.2.1");
  await expect.poll(() => asked.at(-1)).toMatchObject(typed);
});

test("containers are set up from here only where they cannot be used yet", async ({ page }) => {
  let ready = false;
  const lacks = { runtime: "proxmox-lxc", settings: true, firewall: false };
  let missing: Body | null = lacks;
  await offered(page, (_asked, body) => ({
    runtimes: { ...ALL, "proxmox-lxc": ready ? "" : "Not set up yet." },
    containers: missing && { ...(body.containers as Body | null), ...missing },
  }));
  await toWhere(page, "whoami-setup");
  await expect(page.getByTestId("container-setup")).toHaveCount(1);
  ready = true;
  await runs(page, "libvirt-vm").check(); // asks again
  await expect(page.getByTestId("container-setup")).toHaveCount(0);
  ready = false;
  await runs(page, "podman").check();
  await expect(page.getByTestId("container-setup")).toHaveCount(1);
  missing = null; // refused for a reason OpsTend cannot help with
  await runs(page, "libvirt-vm").check();
  await expect(page.getByTestId("container-setup")).toHaveCount(0);
});

test("a proposal to another place is followed as well", async ({ page }) => {
  await page.route("**/api/relocation", (route) => route.fulfill({ json: { offers: [
    { workload: "kuma", name: "Kuma", host: "h", to: "elsewhere", order: 1, stateless: true, text: "Moving it is quick." },
  ] } }));
  let sent: unknown;
  await page.route("**/api/workloads/kuma/relocate", (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ status: 409, json: { detail: "Not on the demo." } });
  });
  await settled(page, "/apps");
  await page.getByTestId("relocation-offers").getByRole("button", { name: "Create preview" }).click();
  await expect.poll(() => sent).toEqual({ runtime: "elsewhere" });
});

test("a node that does not say which way has an address of its own is named as the reason", async ({ page }) => {
  let older = true;
  const without = (body: Body) => ({ own_gateway: undefined, containers: { ...(body.containers as Body | null), runtime: undefined, settings: true, firewall: false } });
  const asked = await offered(page, (_asked, body) => (older ? without(body) : { containers: null }));
  await toWhere(page, "whoami-older");
  const reason = page.getByTestId("address-unsaid");
  await expect(reason).toHaveCount(0); // nobody asked for a machine
  await expect(page.getByTestId("container-setup")).toHaveCount(1); // not hidden for want of a word
  await runs(page, "proxmox-vm").check();
  await expect(reason).toContainText("older version of OpsTend");
  await expect(address(page)).toHaveCount(0);

  older = false; // the next answer is of an updated node
  await page.locator('input[name="env"][value="production"]').check();
  await expect(address(page)).toBeVisible();
  await expect(reason).toHaveCount(0);
  await address(page).fill("192.0.2.50/24");

  older = true; // and the one after it is not: what was typed stays and is sent
  await gateway(page).fill("192.0.2.1");
  await expect.poll(() => asked.at(-1)).toMatchObject({ address: "192.0.2.50/24", gateway: "192.0.2.1" });
  await expect(page.getByTestId("container-setup")).toHaveCount(1);
  await expect(address(page)).toHaveValue("192.0.2.50/24");
  await expect(reason).toHaveCount(0);
});

test("with kept data only its own address is asked for", async ({ page }) => {
  await page.route("**/api/kept-data", (route) => route.fulfill({ json: [{
    id: "whoami-old", name: "Whoami", adapter: "whoami", version: "1", host_name: "server", machine: "vm-whoami-old",
    since: null, backups: 0, bytes: 0, only_backups: false,
  }] }));
  const asked: Body[] = [];
  await page.route("**/api/workloads/preview", (route) => {
    asked.push(route.request().postDataJSON() as Body);
    return route.fulfill({ json: { workload: { services: [] }, candidates: [], host: "h", isolation: [], steps: [], problems: [], runtimes: [], runtime: "proxmox-vm" } });
  });
  await page.goto("/#/apps/install/whoami?kept=whoami-old");
  await expect(page.getByTestId("install-kept")).toBeVisible();
  await page.getByRole("button", { name: "Next" }).click();
  await page.locator('[name="address"]').fill("192.0.2.60");
  await expect(address(page)).toHaveCount(0);
  await expect(page.locator('[data-el="install/runtime"]')).toHaveCount(0);
  await expect.poll(() => asked.at(-1)).toEqual({ adapter: "whoami", id: "whoami-old", name: "Whoami", environment: "production", address: "192.0.2.60", secrets: {} });
});
