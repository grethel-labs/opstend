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

type Wait = { job: string; cluster: string; ready: boolean; until: string; nodes: { name: string; address: string }[]; confirmed_by: string | null };
const inMinutes = (n: number) => new Date(Date.now() + n * 60_000 - 5000).toISOString();
type Ended = { job: string; cluster: string; node: string; how: "on" | "back" | "unknown"; reason: string; at: string; confirmed_by: string | null };
const wait = (more: Partial<Wait> = {}): Wait => ({ job: "j1", cluster: "home", ready: true, until: inMinutes(8), nodes: [{ name: "cn-1", address: "192.0.2.10" }], confirmed_by: null, ...more });

async function proxmox(page: Page, on: boolean, node = false, waiting: Wait[] = [], held = "", ended: Ended[] = []) {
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
      left_out: ["203.0.113.9/32"], services: body.options ? [{ port: "tcp/8096", what: "jellyfin", networks: [] }] : [], unread: [], unheard: on ? [] : ["cn-2"], confirm: held ? "opstend" : "person", confirm_held: held,
    } } });
  });
  await page.route("**/api/proxmox/firewall/home/jobs", (r) => {
    jobs.push(r.request().postDataJSON() as Body);
    return r.fulfill({ json: { id: "j1", title: "Change the Proxmox datacenter firewall", state: "awaiting_approval", steps: [{ title: "The preview" }], fingerprint: "f" } });
  });
  await page.route("**/api/proxmox/firewall-waiting", (r) => r.fulfill({ json: waiting }));
  await page.route("**/api/proxmox/firewall-outcomes", (r) => r.fulfill({ json: ended }));
  await page.route("**/api/proxmox/firewall/home/jobs/*/seen", (r) => {
    const job = new URL(r.request().url()).pathname.split("/").at(-2);
    ended.splice(ended.findIndex((o) => o.job === job), 1);
    return r.fulfill({ json: { job } });
  });
  await page.goto("/#/infra/clusters");
  return { asked, jobs };
}

test("before the first enabling a person sees who keeps access and names more networks", async ({ page }) => {
  const { jobs } = await proxmox(page, false);
  await page.getByRole("button", { name: "Turn on safely" }).click();
  const step = page.getByTestId("who-keeps-access");
  await expect(step.getByText("trusted: signed in to OpsTend · you work from here")).toBeVisible();
  await expect(step.getByText("OpsTend does not know every network that is handed to people")).toBeVisible();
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
  expect(jobs).toEqual([{ scope: "cluster", name: "", options: { enable: 1 }, management: ["10.50.0.0/24"], management_remove: [], confirm: "person", deadline: 600 }]);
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

test("a person chooses who confirms, and for how long", async ({ page }) => {
  const { jobs } = await proxmox(page, false);
  await page.getByRole("button", { name: "Turn on safely" }).click();
  const step = page.getByTestId("who-keeps-access");
  await expect(step.getByRole("radio", { name: /^I do/ })).toBeChecked();
  const minutes = step.getByLabel("Minutes to confirm");
  await expect(minutes).toHaveValue("10");
  await minutes.fill("2");
  await expect(step.getByText("Give between 3 and 30 minutes.")).toBeVisible();
  await expect(step.getByRole("button", { name: "Preview" })).toBeDisabled();
  await step.getByRole("radio", { name: /^OpsTend/ }).check();
  await expect(minutes).toHaveValue("5");
  await minutes.fill("2");
  await step.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("dialog")).toContainText("The preview");
  expect(jobs).toMatchObject([{ confirm: "opstend", deadline: 120 }]);
});

test("while a node has an older version, OpsTend confirms and the page says why", async ({ page }) => {
  const why = "You can confirm it yourself once OpsTend is updated on these nodes: cn-2.";
  const { jobs } = await proxmox(page, false, false, [], why);
  await page.getByRole("button", { name: "Turn on safely" }).click();
  const step = page.getByTestId("who-keeps-access");
  await expect(step).toContainText(why);
  await expect(step.getByRole("radio", { name: /^I do/ })).toBeDisabled();
  await expect(step.getByRole("radio", { name: /^OpsTend/ })).toBeChecked();
  await step.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("dialog")).toContainText("The preview");
  expect(jobs).toMatchObject([{ confirm: "opstend", deadline: 300 }]);
});

test("the firewall waits for a person: until when, where to try, and the button", async ({ page }) => {
  const waiting = [wait()];
  await proxmox(page, true, false, waiting);
  const said: string[] = [];
  await page.route("**/api/proxmox/firewall/home/jobs/j1/confirm", (r) => {
    said.push(r.request().method());
    waiting[0] = wait({ confirmed_by: "anna" });
    return r.fulfill({ json: { job: "j1", confirmed_by: "anna" } });
  });
  const notice = page.getByTestId("firewall-waiting");
  await expect(notice.getByTestId("waiting-until")).toContainText(/Until \d.*, 8 minutes left/);
  await expect(notice.getByRole("link", { name: "Web interface" })).toHaveAttribute("href", "https://192.0.2.10:8006");
  await expect(notice.getByRole("link", { name: "ssh root@192.0.2.10" })).toHaveAttribute("href", "ssh://root@192.0.2.10");

  // Zorec may point at the button, but not press it.
  const zorec = await page.evaluate(async () => {
    await window.page!.ready();
    const id = "pve-waits-home/confirm";
    return { marked: window.page!.mark(id, "important", "Press this once you got in."), pressed: await window.page!.invoke(id, "press") };
  });
  expect(zorec).toEqual({ marked: true, pressed: { ok: false, reason: "Only you can say that you still get in." } });
  expect(said).toEqual([]);

  await notice.getByRole("button", { name: "I can get in" }).click();
  await expect(notice).toContainText("anna confirmed. OpsTend checks once more");
  await expect(notice.getByRole("button", { name: "I can get in" })).toHaveCount(0);
  expect(said).toEqual(["POST"]);
});

test("no button before OpsTend has checked or after the time, and a refusal is said", async ({ page }) => {
  const waiting = [wait({ ready: false })];
  await proxmox(page, true, false, waiting);
  const notice = page.getByTestId("firewall-waiting");
  const button = notice.getByRole("button", { name: "I can get in" });
  await expect(notice).toContainText("OpsTend checks for about two minutes");
  await expect(button).toBeDisabled();
  waiting[0] = wait({ until: inMinutes(-1) });
  await page.reload();
  await expect(notice).toContainText("The time is over. The host turns the firewall off again by itself.");
  await expect(button).toBeDisabled();
  waiting[0] = wait();
  await page.route("**/api/proxmox/firewall/home/jobs/j1/confirm", (r) => r.fulfill({ status: 409, json: { detail: "This no longer waits for you." } }));
  await page.reload();
  await button.click();
  await expect(notice.getByRole("alert")).toHaveText("This no longer waits for you.");
});

test("the notice stands also when OpsTend does not reach Proxmox", async ({ page }) => {
  await proxmox(page, true, false, [wait()]);
  // Found live: a page opened then showed no notice at all.
  await page.route("**/api/proxmox", (r) => r.fulfill({ json: [{ id: "pve", name: "pve", cluster: "home", corosync: null, quorate: null, votes: 1, error: "No answer." }] }));
  await page.reload();
  await expect(page.getByText("No answer.")).toBeVisible();
  await expect(page.getByTestId("firewall-waiting").getByRole("button", { name: "I can get in" })).toBeEnabled();
  let answer = () => {};
  await page.route("**/api/proxmox", async (r) => { // it does not even come to an error yet
    await new Promise<void>((done) => { answer = done; });
    await r.fulfill({ json: [{ id: "pve", name: "pve", cluster: "home", corosync: null, quorate: null, votes: 1, error: "Still no answer." }] });
  });
  await page.reload();
  const button = page.getByTestId("firewall-waiting").getByRole("button", { name: "I can get in" });
  await expect(button).toBeEnabled();
  const same = await button.elementHandle();
  answer();
  await expect(page.getByText("Still no answer.")).toBeVisible();
  expect(await same!.evaluate((el) => el.isConnected), "the button is not made anew under the finger").toBe(true);
});

test("the job leads to the button", async ({ page }) => {
  await proxmox(page, true, false, [wait()]);
  const job = { id: "j1", title: "Change the Proxmox datacenter firewall", category: "network", target: "pve:home", reason: "", requested_by: "anna", state: "running", fingerprint: "f", approved_by: "anna", created_at: inMinutes(-3), updated_at: inMinutes(-1), not_before: null, message: "The firewall is on and waits for you until 12:00 UTC.",
    steps: [{ action: "proxmox.firewall", title: "", effect: "The preview", state: "running", params: { cluster: "home", change: { confirm: "person" } } }] };
  await page.route("**/api/jobs/j1", (r) => r.fulfill({ json: { job, events: [] } }));
  await page.goto("/#/jobs/j1");
  await page.getByRole("link", { name: "Go to “I can get in”" }).click();
  await expect(page.getByTestId("firewall-waiting").getByRole("button", { name: "I can get in" })).toBeInViewport();
  await expect(page).toHaveURL(/el=pve-waits-home/);
});

test("approving a job that waits for the person leads straight to the button", async ({ page }) => {
  const waiting: Wait[] = [];
  await proxmox(page, false, false, waiting);
  await page.route("**/api/proxmox/firewall/home/jobs", (r) => r.fulfill({ json: { id: "j1", title: "Change the Proxmox datacenter firewall", state: "awaiting_approval", fingerprint: "f", steps: [{ action: "proxmox.firewall", title: "The preview", params: { cluster: "home", change: { confirm: "person" } } }] } }));
  await page.route("**/api/jobs/j1/approve", (r) => { waiting.push(wait({ ready: false })); return r.fulfill({ json: {} }); });
  await page.getByRole("button", { name: "Turn on safely" }).click();
  await page.getByTestId("who-keeps-access").getByRole("button", { name: "Preview" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/infra\/clusters\?el=pve-waits-home/);
  await expect(page.getByTestId("firewall-waiting")).toBeInViewport({ timeout: 30_000 });
  await expect(page.getByTestId("who-keeps-access"), "the step is done").toHaveCount(0);
});

test("the waiting notice fits a phone and is accessible", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await proxmox(page, true, false, [wait()]);
  await expect(page.getByTestId("waiting-until")).toBeVisible();
  const { overflow, out } = await sticksOut(page);
  expect(overflow).toBeLessThanOrEqual(1);
  expect(out).toEqual([]);
  expect(await violations(page)).toEqual([]);
});

const outcome = (how: Ended["how"], job = "j1", reason = ""): Ended => ({ job, cluster: "home", node: "", how, reason, at: inMinutes(-5), confirmed_by: how === "on" ? "anna" : null });

test("the page says how it ended until the person has seen it, also when opened later", async ({ page }) => {
  const ended = [outcome("on"), outcome("back", "j2", "The firewall change was taken back: Nobody confirmed in time that they get in.")];
  await proxmox(page, true, false, [], "", ended);
  const notices = page.getByTestId("firewall-ended");
  await expect(notices.first()).toContainText("The firewall stays on");
  await expect(notices.first()).toContainText("anna confirmed, and OpsTend still got in.");
  await expect(notices.last()).toContainText("The firewall was taken back");
  await expect(notices.last()).toContainText("Nobody confirmed in time");
  await expect(notices.last().getByRole("link", { name: "Open the job" })).toHaveAttribute("href", "#/jobs/j2");
  await expect(page.getByRole("status").filter({ hasText: "home: The firewall stays on" })).toHaveCount(1);

  // Zorec may not put it away for the person.
  const zorec = await page.evaluate(async () => {
    await window.page!.ready();
    return window.page!.invoke("pve-ended-j1/seen", "press");
  });
  expect(zorec).toEqual({ ok: false, reason: "Only you can say that you have seen this." });
  await expect(notices).toHaveCount(2);

  // With the keyboard; the focus goes on to what is left.
  await notices.first().getByRole("button", { name: "I have seen this" }).focus();
  await page.keyboard.press("Enter");
  await expect(notices).toHaveCount(1);
  await expect(notices.getByRole("button", { name: "I have seen this" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(notices).toHaveCount(0);
  await expect(page.locator("#main")).toBeFocused();
});

test("how it ended fits a phone and is accessible", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await proxmox(page, true, false, [], "", [outcome("back", "j1", "The firewall change was taken back: OpsTend lost contact with host linux:cn-1 after the change of the firewall."), outcome("unknown", "j2", "Interrupted.")]);
  await expect(page.getByTestId("firewall-ended").last()).toContainText("OpsTend cannot say whether");
  const { overflow, out } = await sticksOut(page);
  expect(overflow).toBeLessThanOrEqual(1);
  expect(out).toEqual([]);
  expect(await violations(page)).toEqual([]);
});
