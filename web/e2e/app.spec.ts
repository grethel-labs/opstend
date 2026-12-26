import { createHmac } from "node:crypto";
import { expect, test, type Page, type Response } from "@playwright/test";
import { approveChange } from "./pages";

/** The code an authenticator app would show (RFC 6238). */
function totp(key: string, at = Date.now()) {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const c of key) bits += alphabet.indexOf(c).toString(2).padStart(5, "0");
  const raw = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)));
  const step = Buffer.alloc(8);
  step.writeBigUInt64BE(BigInt(Math.floor(at / 30000)));
  const digest = createHmac("sha1", raw).update(step).digest();
  const offset = digest[digest.length - 1] & 0x0f;
  return String((digest.readUInt32BE(offset) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

/** "Cancel" only closes the preview: the job stays open in the demo every test shares and locks
 * pages for later ones. So the job `steps` made is rejected afterwards, also when a step failed. */
async function rejectingItsPreview(page: Page, steps: () => Promise<void>) {
  const made: Promise<string | undefined>[] = [];
  const note = (response: Response) => {
    if (response.request().method() !== "POST" || !response.ok()) return;
    made.push(response.json().then((body) => (body?.state === "awaiting_approval" ? (body.id as string) : undefined), () => undefined));
  };
  page.on("response", note);
  try {
    await steps();
  } finally {
    page.off("response", note);
    const { csrf } = await (await page.request.get("/api/session")).json();
    for (const id of await Promise.all(made)) {
      if (id) expect((await page.request.post(`/api/jobs/${id}/reject`, { headers: { "x-csrf-token": csrf }, data: { reason: "" } })).ok()).toBe(true);
    }
  }
}

// The tests run in the order of this file, in one worker, against one demo. Not in serial
// mode: that retries a failure by running the whole file again, and the demo does not go
// back (a decision approved by the first test is gone, so the retry fails there).

// The app keeps asking the API; a route handler still waiting for route.fetch() when a test
// ends would fail with "Test ended" on the next test of the worker. The routes go first.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("operations shows incidents and decisions, and a decision can be approved", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Operations" })).toBeVisible();
  await expect(page.getByText("Incidents")).toBeVisible();
  const decisions = page.locator("section", { has: page.getByRole("heading", { name: "Pending decisions" }) });
  const decision = decisions.locator(".item", { hasText: "Firmware 7.2.123 on sw-workshop" });
  await expect(decision).toBeVisible();
  await decision.getByRole("button", { name: /Approve/ }).click();
  await expect(page.getByRole("dialog")).toContainText("Install firmware on sw-workshop");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
});

test("a guest can be snapshotted through a previewed job", async ({ page }) => {
  await page.goto("/#/infra?tab=guests");
  await page.getByRole("cell", { name: /^photos/ }).click();
  await expect(page.getByRole("heading", { name: "photos" })).toBeVisible();
  await page.getByRole("button", { name: "Snapshot" }).click();
  await page.getByRole("button", { name: "Create preview" }).click();
  await expect(page.getByRole("dialog")).toContainText("Create snapshot");
  await page.getByRole("button", { name: "Approve and run" }).click();
  // Its own job, not a Done of another one the page lists: approving opens it.
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
});

test("the topology renders with excaliplant and elements are selectable", async ({ page }) => {
  await page.goto("/#/network/topology");
  const svg = page.locator(".topo svg");
  await expect(svg).toBeVisible({ timeout: 20_000 });
  await expect(svg).toContainText("sw-workshop");
  // excaliplant puts transparent hit areas over each element; click by position like a user.
  const box = await svg.locator("text", { hasText: "sw-workshop" }).first().boundingBox();
  if (!box) throw new Error("switch not drawn");
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await expect(page.getByRole("link", { name: "Open details" })).toBeVisible();
});

test("several network sources are joined, each with what it reads and can change", async ({ page }) => {
  await page.goto("/#/network/sources");
  const unifi = page.getByTestId("source-unifi-workshop");
  const snmp = page.getByTestId("source-snmp-basement");
  await expect(unifi).toContainText("UniFi");
  await expect(unifi).toContainText("not the official interface");
  await expect(unifi).toContainText("Restart a device");
  await expect(snmp).toContainText("Neighbours (LLDP)");
  await expect(snmp).toContainText("nothing (reads only)");
  // The basement switch comes only over SNMP; its devices table names the source.
  await page.goto("/#/network/devices");
  const row = page.getByRole("row", { name: /sw-basement/ });
  await expect(row).toContainText("SNMP: Basement switch");
  await row.getByRole("link").click(); // the name, its whole cell, opens the device
  await expect(page.getByTestId("device-sources")).toContainText("SNMP: Basement switch");
  // SNMP reads only: nothing to restart from here. The UniFi switch can.
  await expect(page.getByRole("button", { name: "Restart", exact: true })).toHaveCount(0);
  await page.goto("/#/devices/unifi%3Asw");
  await expect(page.getByRole("button", { name: "Restart", exact: true })).toBeVisible();
  // The printer behind the basement switch is shown on its real port.
  await page.goto("/#/network/clients");
  await expect(page.getByRole("row", { name: /printer-basement/ })).toContainText("sw-basement · Port 2");
});

test("a network source of any kind is added with its own fields", async ({ page }) => {
  await page.goto("/#/network/sources");
  await page.getByRole("button", { name: "Add a network source" }).click();
  const kind = page.locator("select[name=source-type]");
  await expect(kind).toHaveValue("unifi");
  await expect(page.locator("input[name=source-api_key]")).toHaveAttribute("type", "password");
  await expect(page.locator("input[name=source-username]")).toHaveCount(0);
  await expect(page.locator("input[name=source-unifi_private]")).toBeVisible();
  await page.locator("select[name=source-unifi_auth]").selectOption("password");
  await expect(page.locator("input[name=source-username]")).toBeVisible();
  await page.locator("select[name=source-unifi_auth]").selectOption("api_key");
  await expect(page.locator("input[name=source-username]")).toHaveCount(0);
  await expect(page.locator("input[name=source-api_key]")).toHaveAttribute("type", "password");
  await kind.selectOption("snmp");
  await expect(page.locator("input[name=source-address]")).toBeVisible();
  await expect(page.locator("input[name=source-user]")).toBeVisible();
  await page.locator("select[name=source-version]").selectOption("2c");
  await expect(page.locator("input[name=source-user]")).toHaveCount(0);
  await expect(page.getByText("SNMP 2c sends the community in plain text")).toBeVisible();
  await kind.selectOption("opnsense");
  await expect(page.locator("input[name=source-api_key]")).toBeVisible();
  await page.locator("input[name=source-name]").fill("Edge firewall");
  await page.locator("input[name=source-url]").fill("https://192.0.2.1");
  await page.locator("input[name=source-api_key]").fill("key");
  await page.locator("input[name=source-api_secret]").fill("secret");
  // Nothing is sent before the person confirmed the certificate.
  await expect(page.getByRole("button", { name: "Read and add" })).toBeDisabled();
  await page.getByRole("button", { name: "Check the certificate" }).click();
  await expect(page.getByTestId("source-fingerprint")).toBeVisible();
  await page.locator("input[name=source-confirm]").check();
  await page.getByRole("button", { name: "Read and add" }).click();
  const added = page.getByTestId("source-opnsense-edge-firewall");
  await expect(added).toContainText("OPNsense");
  await expect(added).toContainText("Port forwards");
  await added.getByRole("button", { name: "Remove" }).click();
  await expect(added).toHaveCount(0);
});

test("network insights join UniFi and Proxmox facts", async ({ page }) => {
  await page.goto("/#/network");
  await expect(page.getByText(/uses VLAN 40, but sw-workshop port 2 does not carry it/)).toBeVisible();
  await expect(page.getByText(/runs at 100 instead of 1000 Mbit\/s/)).toBeVisible();
});

test("the network overview names both ends of a VPN tunnel", async ({ page }) => {
  await page.goto("/#/network");
  const tunnel = page.getByTestId("vpn-tunnel").filter({ hasText: "wg-edge" });
  await expect(tunnel.getByText("edge-01 ⇄ host-b")).toBeVisible();
  await expect(tunnel.getByText("linux:edge-01")).toHaveCount(0);
});

test("path check explains why the guest network is blocked", async ({ page }) => {
  await page.goto("/#/network/path");
  await page.getByLabel(/^From/).selectOption({ label: "phone-tom (Client)" });
  await page.getByLabel(/^To/).selectOption({ label: "media (VM)" });
  await page.getByRole("button", { name: "Check path" }).click();
  await expect(page.getByText("not reachable")).toBeVisible();
});

test("Zorec answers from live state without a language model", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Ask Zorec" }).click();
  await page.getByRole("button", { name: "Which updates are available?" }).click();
  await expect(page.locator(".msg").last()).toContainText("updates available");
});

test("software comparison searches the catalog without external lookup", async ({ page }) => {
  await page.goto("/#/apps?tab=discovery");
  await page.getByLabel("Search the catalog").fill("Paperless");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText("Paperless-ngx", { exact: true })).toBeVisible();
  await expect(page.getByText("This search does not scan installation artifacts.")).toBeVisible();
  await page.getByRole("link", { name: "Open in catalog" }).click();
  await expect(page.getByRole("heading", { name: "Install Paperless-ngx" })).toBeVisible();
});

test("an application is drafted from a repository without AI", async ({ page }) => {
  await page.goto("/#/apps/new");
  await page.getByRole("button", { name: "Load example" }).click();
  await page.getByRole("button", { name: "Without AI: draft with fixed rules" }).click();
  await expect(page.getByText("Draft: Weather station")).toBeVisible();
  await expect(page.getByText(/Provide the secret API_TOKEN/)).toBeVisible();
  await expect(page.getByRole("link", { name: "Test in a sandbox" })).toBeVisible();
});

test("a model builds an adapter, a person approves it", async ({ page }, info) => {
  const name = `Messstation ${info.project.name}`;
  await page.goto("/#/apps/new");
  await page.getByText("Paste the installation instructions").click();
  await page.getByLabel("Installation instructions").fill("docker run -p 80:80 nginx:1.27-alpine");
  await page.getByLabel("Name of the software").fill(name);
  await page.getByRole("button", { name: "Build the adapter with AI" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page.getByText("Check before you approve")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Attempt 2")).toBeVisible();
  await expect(page.getByText("docker.io/library/nginx:1.27-alpine").first()).toBeVisible();
  await page.getByRole("button", { name: "Approve the adapter" }).click();
  await expect(page.getByText("Approved adapter")).toBeVisible();
  await expect(page.getByRole("link", { name: "Install" })).toBeVisible();
});

// Turning a second factor on ends the account's other sessions (its epoch changes). All tests on the
// shared demo server use the account "demo", so this test sets it up on an account of its own; the
// sessions of the tests running next to it stay. The password is made up for the test.
test("a second factor is set up with a code from an authenticator app", async ({ page, browser }) => {
  const name = `factor${Date.now() % 1000000}`;
  const password = "made-up test password (not real)";
  await page.goto("/#/settings?tab=users");
  await page.getByRole("button", { name: "Add an account" }).first().click();
  await page.locator('input[name="new-user-name"]').fill(name);
  await page.locator('input[name="new-user-password"]').fill(password);
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  const row = page.getByRole("listitem").filter({ hasText: name });
  await expect(row).toContainText("Viewer");

  const own = await browser.newContext({ baseURL: test.info().project.use.baseURL, serviceWorkers: "block" });
  try {
    const signedIn = await own.request.post("/api/session", { data: { username: name, password } });
    expect(signedIn.status()).toBe(200);
    const mine = await own.newPage();
    await mine.goto("/#/settings?tab=signin");
    await mine.getByLabel("Your password").fill(password);
    await mine.getByRole("button", { name: "Set up" }).click();
    await expect(mine.getByRole("img", { name: /QR code/ })).toBeVisible();
    const key = await mine.getByTestId("second-factor-key").innerText();
    await mine.getByLabel("Code", { exact: true }).fill(totp(key));
    await mine.getByRole("button", { name: "Turn on", exact: true }).click();
    await expect(mine.getByTestId("recovery-codes")).toContainText("-");
    const known = await mine.evaluate(() => JSON.stringify((window as any).page.index()));
    expect(known).not.toContain(key);
    expect(known).not.toContain((await mine.getByTestId("recovery-codes").innerText()).split("\n")[0]);
    const recovery = (await mine.getByTestId("recovery-codes").innerText()).split("\n")[0];
    await mine.getByRole("button", { name: "I have saved them" }).click();
    await expect(mine.getByText("10 recovery codes left")).toBeVisible();
    await mine.getByLabel("Your password").fill(password);
    await mine.getByLabel("Code", { exact: true }).fill(recovery);
    await mine.getByRole("button", { name: "Turn off", exact: true }).click();
    await expect(mine.getByRole("button", { name: "Set up" })).toBeVisible();
  } finally {
    await own.close();
  }

  // The demo's own session went on through all of it.
  await page.reload();
  await row.getByRole("button", { name: "Remove" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Remove" }).click();
  await expect(row).toHaveCount(0);
});

test("an account for another person is added and removed", async ({ page }) => {
  await page.goto("/#/settings?tab=users");
  await page.getByRole("button", { name: "Add an account" }).first().click();
  await page.locator('input[name="new-user-name"]').fill("Vera");
  await page.locator('input[name="new-user-password"]').fill("a long enough password");
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  const row = page.getByRole("listitem").filter({ hasText: "Vera" });
  await expect(row).toContainText("Viewer");
  await row.getByRole("button", { name: "Remove" }).click();
  await expect(page.getByRole("dialog")).toContainText("stop working at once");
  await page.getByRole("dialog").getByRole("button", { name: "Remove" }).click();
  await expect(row).toHaveCount(0);
});

test("signing in with an identity provider is set up with the addresses to register", async ({ page }) => {
  await page.goto("/#/settings?tab=users");
  const card = page.getByTestId("oidc-settings");
  await expect(card).toContainText("/api/auth/oidc/callback");
  await card.locator('input[name="oidc-enabled"]').check();
  await card.locator('input[name="oidc-issuer"]').fill("https://auth.example/application/o/opstend");
  await card.locator('input[name="oidc-client-id"]').fill("opstend");
  await card.locator('input[name="oidc-admins"]').fill("ops-admins, it");
  await card.getByRole("button", { name: "Save" }).click();
  await expect(card).toContainText("Saved");
  await page.reload();
  await expect(page.getByTestId("oidc-settings").locator('input[name="oidc-admins"]')).toHaveValue("ops-admins, it");
});

test("OpsTend's own backup is set up with a recovery code that is shown once", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("OpsTend itself has no backup yet")).toBeVisible();
  await page.getByRole("link", { name: "Set it up", exact: true }).click();
  await page.getByRole("button", { name: "Create recovery code" }).click();
  await page.getByRole("dialog").locator('[name="account-password"]').fill("the demo asks for none");
  await page.getByRole("dialog").getByRole("button", { name: "Create" }).click();
  await expect(page.getByTestId("copy-value").first()).toHaveText(/^([0-9A-HJKMNP-TV-Z]{4}-){13}[0-9A-HJKMNP-TV-Z]{4}$/);
  await page.getByRole("button", { name: "I have saved the code" }).click();
  await expect(page.getByRole("cell", { name: "Current" }).first()).toBeVisible();
  await page.goto("/#/");
  await expect(page.getByRole("heading", { name: "Operations" })).toBeVisible();
  await expect(page.getByText("OpsTend itself has no backup yet")).toHaveCount(0);
});

test("the key for stored secrets is replaced, with what that does not do", async ({ page }) => {
  await page.goto("/#/settings?tab=recovery");
  const card = page.locator("section", { has: page.getByRole("heading", { name: "Key for stored secrets" }) });
  const before = await card.getByText(/Key: [0-9a-f]{8}/).innerText();
  await card.getByRole("button", { name: "Replace the key" }).click();
  await expect(page.getByRole("dialog")).toContainText("does not make secret again");
  await page.locator('[name="key-password"]').fill("the demo asks for none");
  await page.getByRole("dialog").getByRole("button", { name: "Replace", exact: true }).click();
  await expect(card).toContainText("Last replaced", { timeout: 20_000 });
  await expect(card.getByText(/Key: [0-9a-f]{8}/)).not.toHaveText(before);
});

test("OpenBao keeps the secrets, and OpsTend's own access data is named as such", async ({ page }) => {
  await page.goto("/#/settings?tab=secrets");
  const where = page.locator("section", { has: page.getByRole("heading", { name: "Where secrets are kept" }) });
  await expect(where).toContainText("OpenBao holds the secrets of applications and services.");
  await expect(where).toContainText("OpenBao, run by OpsTend");
  const own = page.locator("section", { has: page.getByRole("heading", { name: "OpsTend's own access data" }) });
  await expect(own).toContainText("Repairing or restoring OpenBao never needs OpenBao.");
  // The built-in store is no choice for applications any more.
  await expect(page.getByRole("button", { name: /Move .*back/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Stop using/ })).toHaveCount(0);
});

test("an application outside OpsTend gets read access to OpenBao and its values", async ({ page }) => {
  await page.goto("/#/settings?tab=secrets");
  const card = page.locator("section", { has: page.getByRole("heading", { name: "Access for applications outside OpsTend" }) });
  await expect(card).toContainText("never write");
  const row = card.locator("tr", { hasText: "workstation" });
  await expect(row).toContainText("apps/workstation/");
  // A new access: role ID and secret ID once, never again.
  await card.locator('[name="access-name"]').fill("printer");
  await card.getByRole("button", { name: "Create access" }).click();
  const issued = card.getByTestId("app-access-issued");
  await expect(issued).toContainText("They are shown once");
  await expect(issued.locator('[name="issued-secret-id"]')).toHaveValue(/^demo-/);
  await issued.getByRole("button", { name: "I have kept them" }).click();
  await expect(card.getByTestId("app-access-issued")).toHaveCount(0);
  await expect(card.locator("tr", { hasText: "printer" })).toContainText("apps/printer/");
  // Values: listed by path and field, a generated one shown once, revealed on request.
  await row.getByRole("button", { name: "Values" }).click();
  const values = card.getByTestId("app-values");
  await expect(values).toContainText("ws-main/anna");
  await values.locator('[name="value-path"]').fill("ws-main/ben");
  await values.getByRole("button", { name: "Store" }).click();
  const shown = values.getByTestId("app-value-shown");
  await expect(shown.locator('[name="shown-value"]')).toHaveValue(/^[A-Za-z0-9]{32}$/);
  const generated = await shown.locator('[name="shown-value"]').inputValue();
  await shown.getByRole("button", { name: "Hide" }).click();
  await expect(values.locator("tr", { hasText: "ws-main/ben" })).toContainText("password");
  await expect(values).not.toContainText(generated);
  await values.getByRole("button", { name: "Reveal password of ws-main/ben" }).click();
  await expect(values.getByTestId("app-value-shown").locator('[name="shown-value"]')).toHaveValue(generated);
  // Paths outside the access are refused with the reason.
  await values.locator('[name="value-path"]').fill("../other/x");
  await values.getByRole("button", { name: "Store" }).click();
  await expect(values).toContainText("Each part of a path");
  await card.getByRole("button", { name: "Remove the access printer" }).click();
  await expect(card.locator("tr", { hasText: "printer" })).toHaveCount(0);
});

test("the demo shows two storage locations with the state of the copies", async ({ page }) => {
  await page.goto("/#/settings?tab=storage");
  await expect(page.getByTestId("location-nas")).toContainText("Backup target 1");
  await expect(page.getByTestId("location-internxt")).toContainText("Backup target 2");
  await expect(page.getByTestId("location-nas")).toContainText("https://nas.example.com/remote.php/dav/files/backup");
  await expect(page.getByText("Internxt · failed").first()).toBeVisible();
  await expect(page.getByText("NAS · Outside").first()).toBeVisible();
});

const LOCATIONS = {
  locations: [
    { id: "aa11", name: "NAS at the first site", kind: "webdav", target: { url: "https://nas.example.com/dav", user: "me" }, where: "https://nas.example.com/dav/opstend", use: "backup", append_only: false, own_repository_key: false, needs_sign_in: false,
      checked: { ok: true, at: new Date().toISOString(), reachable_from: ["a"], free_bytes: 50e9, total_bytes: 1e12 }, created_at: "2026-12-01T00:00:00+00:00" },
    { id: "bb22", name: "Internxt", kind: "internxt", target: { email: "me@example.com", path: "opstend" }, where: "internxt:me@example.com:opstend", use: "backup", append_only: false, own_repository_key: false, needs_sign_in: false,
      checked: { ok: false, at: "2026-12-01T00:00:00+00:00", errors: { a: "Sign-in failed." } }, created_at: "2026-12-01T00:00:00+00:00" },
  ],
  rules: { backup_targets: [{ location: "aa11", keep: { daily: 7, weekly: 4, monthly: 6 } }, { location: "bb22", keep: { daily: 3, weekly: 2, monthly: 1 } }] },
  applications: [
    { workload: "w1", name: "Wiki", backup: new Date().toISOString(), copies: { aa11: { state: "copied", at: new Date().toISOString(), error: "" }, bb22: { state: "failed", at: "2026-12-01T00:00:00+00:00", error: "Sign-in failed." } } },
  ],
};

// The service worker would answer these requests itself and hide the mocks.
test.describe("storage locations", () => {
  test.use({ serviceWorkers: "block" });

  test("storage outside the fleet is set up, with an honest warning until then", async ({ page }) => {
    await page.route("**/api/storage", (route) => route.fulfill({ json: { locations: [], rules: { backup_targets: [] }, applications: [] } }));
    await page.goto("/#/settings?tab=offsite"); // the old link opens the storage tab
    await expect(page.getByRole("tab", { name: "Storage" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText("Backups only exist on your own machines.")).toBeVisible();
    await page.getByRole("button", { name: "Add storage" }).click();
    for (const kind of ["S3", "SFTP", "WebDAV", "Internxt", "rclone", "REST server"]) await expect(page.getByRole("button", { name: kind, exact: true })).toBeVisible();
    await page.getByRole("button", { name: "SFTP" }).click();
    await expect(page.locator('[name="storage-host_key"]')).toBeVisible();
    await page.locator('[name="storage-name"]').fill("Office server");
    await page.locator('[name="storage-host"]').fill("backup.example.com");
    await page.locator('[name="account-password"]').fill("the demo asks for none");
    await page.getByRole("button", { name: "Check and save" }).click();
    await expect(page.getByText("The demo does not connect to any storage.")).toBeVisible();
  });

  test("a WebDAV location is added, listed with its backup targets and warnings", async ({ page }) => {
    let sent: Record<string, unknown> | undefined;
    let added = false;
    await page.route("**/api/storage", (route) => route.fulfill({ json: added ? LOCATIONS : { locations: [], rules: { backup_targets: [] }, applications: [] } }));
    await page.route("**/api/storage/locations", (route) => {
      sent = route.request().postDataJSON();
      added = true;
      return route.fulfill({ json: { id: "aa11", created: true, copies: 0, password: "once-shown-password" } });
    });
    await page.goto("/#/settings?tab=storage");
    await page.getByRole("button", { name: "Add storage" }).click();
    await page.getByRole("button", { name: "WebDAV", exact: true }).click();
    await page.locator('[name="storage-url"]').fill("http://nas.example.com/dav");
    await expect(page.getByText("Without https the password travels readable.")).toBeVisible();
    await page.locator('[name="storage-url"]').fill("https://nas.example.com/dav");
    await expect(page.getByText("Without https the password travels readable.")).toHaveCount(0);
    await page.locator('[name="storage-vendor"]').selectOption("owncloud");
    await page.locator('[name="storage-user"]').fill("me");
    await page.locator('[name="storage-login"]').fill("app-password");
    await page.locator('[name="storage-name"]').fill("NAS at the first site");
    await page.locator('[name="account-password"]').fill("mine");
    await page.getByRole("button", { name: "Check and save" }).click();
    await expect(page.getByTestId("new-repository-password").getByTestId("copy-value")).toHaveText("once-shown-password");
    expect(sent).toMatchObject({
      your_password: "mine", name: "NAS at the first site", kind: "webdav", backup_target: true, append_only: false,
      target: { url: "https://nas.example.com/dav", vendor: "owncloud", user: "me" }, secrets: { login: "app-password" },
    });
    expect(Object.keys(sent!.target as object)).not.toContain("bucket");
    await page.getByRole("button", { name: "I have saved it" }).click();
    const row = page.getByTestId("location-aa11");
    await expect(row).toContainText("Backup target 1");
    await expect(row).toContainText("https://nas.example.com/dav/opstend");
    await expect(page.getByTestId("location-bb22")).toContainText("Not reached");
    await expect(page.getByTestId("target-bb22")).toContainText("2. Internxt");
    const wiki = page.getByTestId("app-w1");
    await expect(wiki).toContainText("NAS at the first site · Outside");
    await expect(wiki).toContainText("Internxt · failed");
    await expect(page.getByText("Copies to Internxt have not worked for a day")).toBeVisible();
    await expect(page.getByText("Less than a tenth of NAS at the first site is free.")).toBeVisible();
  });

  test("the password of an existing repository is asked for only when the API says so", async ({ page }) => {
    await page.route("**/api/storage", (route) => route.fulfill({ json: { locations: [], rules: { backup_targets: [] }, applications: [] } }));
    await page.route("**/api/storage/locations", (route) => {
      const body = route.request().postDataJSON();
      if (!body.secrets.password) return route.fulfill({ status: 409, json: { detail: { need: "password", detail: "A repository is there." } } });
      return route.fulfill({ json: { id: "dd44", created: false, copies: 3, password: null } });
    });
    await page.goto("/#/settings?tab=storage");
    await page.getByRole("button", { name: "Add storage" }).click();
    await expect(page.locator('[name="storage-password"]')).toHaveCount(0);
    await page.locator('[name="storage-name"]').fill("Old");
    await page.locator('[name="storage-endpoint"]').fill("https://s3.example.com");
    await page.locator('[name="storage-bucket"]').fill("copies");
    await page.locator('[name="storage-access_key"]').fill("A");
    await page.locator('[name="storage-secret_key"]').fill("S");
    await page.locator('[name="account-password"]').fill("mine");
    await page.getByRole("button", { name: "Check and save" }).click();
    await expect(page.getByText("A repository is there.")).toBeVisible();
    await page.locator('[name="storage-password"]').fill("own");
    await page.getByRole("button", { name: "Check and save" }).click();
    await expect(page.locator('[name="storage-password"]')).toHaveCount(0);
  });

  test("Internxt asks for the two-factor code only when the server needs one", async ({ page }) => {
    const sent: Record<string, any>[] = [];
    await page.route("**/api/storage", (route) => route.fulfill({ json: { locations: [], rules: { backup_targets: [] }, applications: [] } }));
    await page.route("**/api/storage/locations", (route) => {
      const body = route.request().postDataJSON();
      sent.push(body);
      if (!body.secrets.code) return route.fulfill({ status: 409, json: { detail: { need: "code", detail: "Internxt asks for a two-factor code." } } });
      return route.fulfill({ json: { id: "cc33", created: true, copies: 0, password: null } });
    });
    await page.goto("/#/settings?tab=storage");
    await page.getByRole("button", { name: "Add storage" }).click();
    await page.getByRole("button", { name: "Internxt", exact: true }).click();
    await expect(page.getByText("Needs an Internxt plan that allows rclone.")).toBeVisible();
    await expect(page.getByText("This direct way stays the recommended one.")).toBeVisible();
    await expect(page.locator('[name="storage-code"]')).toHaveCount(0);
    await page.locator('[name="storage-name"]').fill("Internxt");
    await page.locator('[name="storage-email"]').fill("me@example.com");
    await page.locator('[name="storage-path"]').fill("opstend");
    await page.locator('[name="storage-login"]').fill("secret");
    await page.locator('[name="account-password"]').fill("mine");
    await page.getByRole("button", { name: "Check and save" }).click();
    await expect(page.getByText("Internxt asks for a two-factor code.")).toBeVisible();
    await page.locator('[name="storage-code"]').fill("123456");
    await page.getByRole("button", { name: "Check and save" }).click();
    await expect(page.locator('[name="storage-code"]')).toHaveCount(0);
    expect(sent).toHaveLength(2);
    expect(sent[1]).toMatchObject({ kind: "internxt", target: { email: "me@example.com", path: "opstend" }, secrets: { login: "secret", code: "123456" } });
  });

  test("a pasted rclone remote that reads files of the machine is refused with the reason", async ({ page }) => {
    await page.route("**/api/storage", (route) => route.fulfill({ json: { locations: [], rules: { backup_targets: [] }, applications: [] } }));
    await page.route("**/api/storage/locations", (route) => route.fulfill({ status: 422, json: { detail: "The remote type local is refused: it reads the files of this machine." } }));
    await page.goto("/#/settings?tab=storage");
    await page.getByRole("button", { name: "Add storage" }).click();
    await page.getByRole("button", { name: "rclone", exact: true }).click();
    await expect(page.getByText("Paste one remote as `rclone config show` prints it.")).toBeVisible();
    await page.locator('[name="storage-name"]').fill("Mine");
    await page.locator('[name="storage-path"]').fill("data");
    await page.locator('[name="storage-remote"]').fill("[mine]\ntype = local");
    await page.locator('[name="account-password"]').fill("mine");
    await page.getByRole("button", { name: "Check and save" }).click();
    await expect(page.getByRole("alert")).toContainText("The remote type local is refused");
  });

  test("what is there and bringing back ask which backup target", async ({ page }) => {
    const looked: string[] = [];
    const fetched: Record<string, unknown>[] = [];
    await page.route("**/api/storage", (route) => route.fulfill({ json: LOCATIONS }));
    await page.route("**/api/offsite/copies?*", (route) => {
      looked.push(new URL(route.request().url()).searchParams.get("location") ?? "");
      return route.fulfill({ json: [{ snapshot: "ab".repeat(8), time: "2026-12-01T02:00:00+00:00", workload: "w1", backup: "b1", name: "Wiki", listed: true }] });
    });
    await page.route("**/api/offsite/fetch", (route) => {
      fetched.push(route.request().postDataJSON());
      return route.fulfill({ status: 409, json: { detail: "stop here" } });
    });
    await page.goto("/#/settings?tab=storage");
    const where = page.locator('[name="storage-copies-location"]');
    await where.selectOption("bb22");
    await page.getByRole("button", { name: "Look", exact: true }).click();
    await expect.poll(() => looked).toEqual(["bb22"]);
    await page.getByRole("button", { name: "Bring back" }).click();
    await expect.poll(() => fetched.length).toBe(1);
    expect(fetched[0]).toMatchObject({ workload: "w1", location: "bb22" });
  });

  test("the backup rules of an application go to all targets, none or chosen ones", async ({ page }) => {
    const sent: Record<string, any>[] = [];
    await page.route("**/api/storage", (route) => route.fulfill({ json: LOCATIONS }));
    await page.goto("/#/apps/kuma");
    const outside = page.locator('[name="backup-outside"]');
    await expect(outside).toBeVisible();
    await page.route("**/backup-policy", (route) => {
      sent.push(route.request().postDataJSON());
      return route.fulfill({ json: sent.at(-1) });
    });
    // A changed rule is put forward in the band at the bottom. The server is answered here, so no job.
    const save = () => page.locator(".saveband").getByRole("button", { name: "Save" }).click();
    await outside.selectOption("chosen");
    await save();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toMatchObject({ enabled: true, outside: ["aa11"] });
    await outside.selectOption("none");
    await save();
    await expect.poll(() => sent.length).toBe(2);
    expect(sent[1].outside).toBe("none");
  });
});

test("system services and applications are told apart", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.getByTestId("program-tile").filter({ hasText: "ntfy" })).toContainText("System service");
  await expect(page.getByTestId("program-tile").filter({ hasText: "Uptime Kuma" })).not.toContainText("System service");
  // The old address of the tab leads to the new page of system services.
  await page.goto("/#/apps?tab=system");
  await expect(page).toHaveURL(/#\/apps\/system$/);
  await expect(page.getByTestId("slot-notifications")).toContainText("Run by OpsTend");
  await expect(page.getByTestId("slot-storage")).toContainText("Not possible yet");
  // The demo's ntfy server offers the slot, but no channel points at it; the entry is used.
  await expect(page.locator('[data-el="slots/notifications/app-push"]')).toContainText("not in use");
  await expect(page.locator('[data-el="slots/public-entry/app-entry"]')).not.toContainText("not in use");
  await expect(page.getByTestId("slot-backups")).toContainText("A copy goes outside the fleet, encrypted, to");
});

/** Puts Uptime Kuma's rule back to "ask", so that a test that failed half way leaves the demo
 * as it found it. `jobs` are the ones it made: one still waiting would be in the way. */
async function askAgain(page: Page, jobs: string[]) {
  const headers = { "x-csrf-token": (await (await page.request.get("/api/session")).json()).csrf };
  const read = async (path: string) => (await page.request.get(path)).json();
  for (const at of jobs) {
    if ((await read(at)).job.state === "awaiting_approval") await page.request.post(`${at}/reject`, { headers, data: { reason: "" } });
  }
  const made = await page.request.put("/api/workloads/kuma/recovery-policy", { headers, data: { recovery: "ask" } });
  expect(made.ok()).toBe(true);
  if (made.status() !== 202) return; // it holds already
  const { job } = await read(made.headers().location);
  expect((await page.request.post(`/api/jobs/${job.id}/approve`, { headers, data: { fingerprint: job.fingerprint } })).ok()).toBe(true);
  await expect.poll(async () => (await read("/api/workloads/kuma/recovery")).policy).toBe("ask");
}
/** The jobs the saves of this page make. */
function savedJobs(page: Page) {
  const jobs: string[] = [];
  page.on("response", (r) => { if (r.url().endsWith("/recovery-policy") && r.status() === 202) jobs.push(r.headers().location); });
  return jobs;
}

test("an application says what happens when its host is gone", async ({ page }) => {
  const jobs = savedJobs(page);
  await page.goto("/#/apps/kuma");
  const choice = page.locator('select[name="recovery-policy"]');
  await expect(choice).toHaveValue("ask");
  try {
    await choice.selectOption("automatic");
    await page.getByRole("button", { name: "Save" }).click();
    await approveChange(page);
    await expect(choice).toHaveValue("automatic");
    await choice.selectOption("ask");
    await page.getByRole("button", { name: "Save" }).click();
    await approveChange(page);
  } finally {
    await askAgain(page, jobs);
  }
});

test.describe("a slow answer to a saved rule", () => {
  test.use({ serviceWorkers: "block" });

  test("does not throw away what was chosen meanwhile", async ({ page }) => {
    // The save ends when the page has seen its job run: that answer is held back here.
    let hold = false;
    let release = () => {};
    const released = new Promise<void>((done) => { release = done; });
    await page.route("**/api/jobs/*", async (route) => {
      if (hold) await released;
      await route.continue();
    });
    page.on("request", (r) => { if (r.url().endsWith("/approve")) hold = true; });
    const jobs = savedJobs(page);
    await page.goto("/#/apps/kuma");
    const choice = page.locator('select[name="recovery-policy"]');
    await expect(choice).toHaveValue("ask");
    try {
      await choice.selectOption("automatic");
      await page.getByRole("button", { name: "Save" }).click();
      await approveChange(page);
      await expect(choice).toHaveValue("automatic");
      await choice.selectOption("off");
      const answered = page.waitForResponse((r) => /\/api\/jobs\/[^/]+$/.test(r.url()));
      release();
      await (await answered).finished();
      await expect(page.getByRole("region", { name: "Unsaved changes" })).toContainText("1 change, not saved");
      await expect(choice).toHaveValue("off");
    } finally {
      release();
      await askAgain(page, jobs);
    }
  });
});

test("which nodes may decide is chosen with what it means", async ({ page }) => {
  await page.goto("/#/cluster");
  const row = page.getByRole("row", { name: /nuc-c/ });
  await row.getByRole("button", { name: "May nuc-c be a controller?" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("loses its vote");
  await dialog.getByRole("button", { name: "Apply" }).click();
  await approveChange(page, "May be a controller: yes → no");
  await expect(row.getByRole("button", { name: "May nuc-c be a controller?" })).toHaveAccessibleName("May nuc-c be a controller? No");
});

test("the cluster page says what happens if each node fails", async ({ page }) => {
  await page.goto("/#/cluster");
  const lines = page.getByTestId("if-fails");
  await expect(lines.first()).toBeVisible();
  await expect(lines.filter({ hasText: /^If nuc-c fails, / })).toHaveCount(1);
});

test("removing a node shows what it means before anything happens", async ({ page }) => {
  await page.goto("/#/cluster");
  await page.getByRole("row", { name: /nuc-c|edge-01|pve-01/ }).first().getByRole("button", { name: "Remove" }).click();
  await expect(page.getByRole("dialog")).toContainText("can no longer connect to the cluster");
  await expect(page.getByRole("dialog")).toContainText("stolen");
  await page.getByRole("button", { name: "Cancel" }).click();
});

test("a setting of an installed application is changed as a job", async ({ page }) => {
  await rejectingItsPreview(page, async () => {
    await page.goto("/#/apps/mqtt-broker");
    const button = page.getByRole("button", { name: "Apply changes" });
    await expect(button).toBeDisabled();
    await page.locator('input[name="change-allow_anonymous"]').check();
    await button.click();
    await expect(page.getByRole("dialog")).toContainText("Allow clients without a password");
    await expect(page.getByRole("dialog")).not.toContainText("allow_anonymous");
    await expect(page.getByRole("dialog")).toContainText("copy of the data");
    await page.getByRole("button", { name: "Cancel" }).click();
  });
});

test("a newer adapter version is offered with what it changes and installed as a job", async ({ page }) => {
  await rejectingItsPreview(page, async () => {
    await page.goto("/#/updates");
    await expect(page.getByRole("link", { name: /ntfy/ })).toContainText("Adapter 0.9.0 → 1.0.0");
    await page.getByRole("link", { name: /ntfy/ }).click();
    const offer = page.getByTestId("adapter-update");
    await expect(offer).toContainText("v2.13.0 → v2.14.0 (sha256:5555555555");
    await offer.getByRole("button", { name: "Update" }).click();
    await expect(page.getByRole("dialog")).toContainText("version 1.0.0 of its adapter");
    await expect(page.getByRole("dialog")).toContainText("copy of its data");
    await page.getByRole("button", { name: "Cancel" }).click();
  });
});

test("a newer application version is offered and installed as a job", async ({ page }) => {
  await rejectingItsPreview(page, async () => {
    await page.goto("/#/updates");
    await expect(page.getByRole("link", { name: /MQTT Broker/ })).toContainText("new image");
    await page.getByRole("link", { name: /Uptime Kuma/ }).click();
    // Said once, on the drawing of the way from what runs to what is offered.
    await expect(page.getByTestId("app-versions").getByText("New major version")).toBeVisible();
    await page.getByRole("button", { name: "Update" }).click();
    await expect(page.getByRole("dialog")).toContainText("copy of its data");
    await page.getByRole("button", { name: "Cancel" }).click();
  });
});

test("an offered version shows its release notes as text and the advisory it fixes", async ({ page }) => {
  await page.goto("/#/apps/kuma");
  const advisories = page.getByTestId("advisories");
  await expect(advisories).toContainText("app 1.23.16 is affected by GHSA-demo-0001-kuma.");
  await expect(advisories).toContainText("The offered version 2 fixes it.");
  await expect(advisories.getByRole("link", { name: "Read the advisory" })).toHaveAttribute("href", "https://github.com/louislam/uptime-kuma/security/advisories");
  await expect(page.getByText("Fixes a security advisory").first()).toBeVisible();
  const notes = page.getByTestId("release-notes");
  // Collapsed: what it mentions is visible, the text only when opened.
  await expect(notes.locator("summary")).toContainText("Release notes (2)");
  await expect(notes.locator("summary")).toContainText("Breaking change");
  await expect(notes.locator("summary")).toContainText("Migration");
  await expect(notes.getByText("Node.js 18 is no longer supported.")).toBeHidden();
  await notes.locator("summary").click();
  const line = notes.locator(".marked", { hasText: "Node.js 18 is no longer supported." });
  await expect(line).toBeVisible();
  await expect(line.locator(".mark")).toHaveText("Breaking change");
  await expect(notes.locator(".marked", { hasText: "migrated to a new database layout" }).locator(".mark")).toHaveText("Migration");
  // A small part of Markdown is shown as structure: headings, items, alerts, code and links.
  await expect(notes.locator(".heading b", { hasText: "Breaking changes" })).toHaveText("Breaking changes");
  await expect(notes.getByText("### Breaking changes")).toHaveCount(0);
  await expect(line).toHaveJSProperty("tagName", "LI");
  const alert = notes.locator("blockquote.alert.important");
  await expect(alert.locator(".alert-label")).toHaveText("Important");
  await expect(alert).not.toContainText("[!IMPORTANT]");
  await expect(alert.locator("code")).toHaveText("/app/data");
  const list = notes.getByRole("link", { name: "list" });
  await expect(list).toHaveAttribute("href", "https://github.com/louislam/uptime-kuma/releases");
  await expect(list).toHaveAttribute("title", "https://github.com/louislam/uptime-kuma/releases");
  await expect(list).toHaveAttribute("rel", "noopener noreferrer");
  await expect(notes.locator(".link-host")).toHaveText(" (github.com)");
  await expect(notes.getByRole("link", { name: "On GitHub" }).first()).toHaveAttribute("href", "https://github.com/louislam/uptime-kuma/releases/tag/2.0.1");
  await expect(notes.getByRole("link", { name: "Source repository" })).toHaveAttribute("href", "https://github.com/louislam/uptime-kuma");
  // The proposal to install the version that fixes it waits for a person.
  // Only the hash changes here, so the application page can still be on screen for a
  // moment (its jobs also name Uptime Kuma): wait for the Updates page first.
  await page.goto("/#/updates");
  await expect(page.getByRole("heading", { name: "Coordinated rollout" })).toBeVisible();
  await expect(page.getByRole("link", { name: /Uptime Kuma/ })).toContainText("Fixes a security advisory");
});

test.describe("release notes from an answer", () => {
  // The answer is changed on its way, so the offline cache must not answer instead.
  test.use({ serviceWorkers: "block" });

  test("release notes written by others never become markup or a link that runs something", async ({ page }) => {
    const hostile = [
      "<script>window.__ran = true</script>",
      '<img src=x onerror="window.__ran = true">',
      "<b>not bold</b>",
      "[click me](javascript:window.__ran=true)",
      "- [item](JavaScript:alert(1)) and javascript:alert(1)",
      "> [!CAUTION]",
      "> <iframe src=https://example.org></iframe>",
    ];
    await page.route(/\/api\/workloads\/[^/]+\/updates$/, async (route) => {
      let data;
      try {
        data = await (await route.fetch()).json();
      } catch {
        return; // The page dropped this request meanwhile (WebKit disposes its answer); a later one is changed.
      }
      const notes = data.items.find((i: { notes?: unknown }) => i.notes)?.notes;
      if (!notes) return route.fulfill({ json: data });
      notes.releases[0].lines = hostile.map((text) => ({ text, marks: [] }));
      notes.more = 19;
      notes.problem = "A reason shown as text.";
      await route.fulfill({ json: data });
    });
    await page.goto("/#/apps/kuma");
    const notes = page.getByTestId("release-notes");
    await notes.locator("summary").click();
    const text = notes.getByTestId("release-text").first();
    await expect(text).toContainText("<script>window.__ran = true</script>");
    await expect(text).toContainText("<b>not bold</b>");
    await expect(text).toContainText("[click me](javascript:window.__ran=true)");
    await expect(text.locator("script, img, iframe, b:not(.alert-label)")).toHaveCount(0);
    await expect(text.locator("a")).toHaveCount(1);
    await expect(text.locator("a")).toHaveAttribute("href", "https://example.org/");
    await expect(text.locator("blockquote.caution .alert-label")).toHaveText("Caution");
    expect(await page.evaluate(() => (window as unknown as { __ran?: boolean }).__ran)).toBeUndefined();
    // The lines under the releases are apart from each other.
    const more = notes.getByText("Releases in between that are not shown: 19.");
    const source = notes.getByRole("link", { name: "Source repository" });
    const reason = notes.getByText("A reason shown as text.");
    const [a, b, c] = [await more.boundingBox(), await reason.boundingBox(), await source.boundingBox()];
    expect(b!.y).toBeGreaterThanOrEqual(a!.y + a!.height - 1);
    expect(c!.y).toBeGreaterThanOrEqual(b!.y + b!.height - 1);
  });
});

test("an application is backed up and shows that its backup restores", async ({ page }) => {
  await page.goto("/#/apps/kuma");
  const card = page.locator(".card", { has: page.getByRole("button", { name: "Back up now" }) }).first();
  await expect(card.getByText("Restore tested").first()).toBeVisible();
  await expect(card.getByText("every night").first()).toBeAttached();
  await page.getByRole("button", { name: "Back up now" }).click();
  await expect(page.getByRole("dialog")).toContainText("Back up");
  await page.getByRole("button", { name: "Approve and run" }).click();
  // Approving opens the job's page once the approval is answered; only then is its
  // "Done" the backup's (the application's page has pills of its own).
  await expect(page).toHaveURL(/#\/jobs\//, { timeout: 20_000 });
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps/kuma");
  await expect(page.getByText("By hand").first()).toBeVisible();
  // Each backup says how big its data is and how much of it took new room.
  await expect(card.getByText(/ of it stored for the first time/).first()).toBeVisible();
});

test.describe("leaving while a job is approved", () => {
  // The app's service worker takes over the page, and in Safari a request of such a page
  // does not pass page.route: the approval was never held back there. Only these tests
  // hold a POST back to force an order, so only they do without the service worker.
  test.use({ serviceWorkers: "block" });

  // Returns once the approval is on its way and held back; `release` lets it through.
  async function approveAndHold(page: Page) {
    let release!: () => void;
    let arrived!: () => void;
    const answered = new Promise<void>((r) => (release = r));
    const held = new Promise<void>((r) => (arrived = r));
    await page.route("**/api/jobs/*/approve", async (route) => {
      arrived();
      await answered;
      await route.continue();
    });
    await page.goto("/#/apps/kuma");
    await page.getByRole("button", { name: "Back up now" }).click();
    await expect(page.getByRole("dialog")).toContainText("Back up");
    const approval = page.waitForResponse("**/api/jobs/*/approve");
    await page.getByRole("button", { name: "Approve and run" }).click();
    await held;
    return { release, approval };
  }

  test("whoever leaves while a job is approved stays where they went", async ({ page }) => {
    // The answer to an approval comes late (a short job runs first); by then the person
    // may be on another page, and is not taken away from it to the job.
    const { release, approval } = await approveAndHold(page);
    await page.goto("/#/hosts");
    release();
    await approval;
    await page.waitForTimeout(300);
    await expect(page).toHaveURL(/#\/hosts$/);
  });

  test("whoever leaves while a job is approved and comes back is not taken to the job", async ({ page }) => {
    // Back on the same page by the time the answer comes, the person still moved on in between.
    const { release, approval } = await approveAndHold(page);
    await page.goto("/#/hosts");
    await expect(page).toHaveURL(/#\/hosts$/);
    await page.goto("/#/apps/kuma");
    release();
    await approval;
    await page.waitForTimeout(300);
    await expect(page).toHaveURL(/#\/apps\/kuma$/);
  });

  test("whoever leaves just as the answer to an approval comes is not taken to the job", async ({ page }) => {
    // The address changes at once, the event that tells the app comes a moment later. The
    // answer can be handled in between: here the page is left right as the answer is read.
    await page.addInitScript(() => {
      const text = Response.prototype.text;
      Response.prototype.text = async function (this: Response) {
        const body = await text.call(this);
        if (this.url.endsWith("/approve")) window.location.hash = "/hosts";
        return body;
      };
    });
    const { release, approval } = await approveAndHold(page);
    release();
    await approval;
    await page.waitForTimeout(300);
    await expect(page).toHaveURL(/#\/hosts$/);
  });
});

test("an application is installed into a sandbox with isolation preview", async ({ page }) => {
  await page.goto("/#/apps");
  await page.getByTestId("program-tile").filter({ hasText: "Whoami test service" }).getByRole("link", { name: "Install" }).click();
  await expect(page.getByRole("heading", { name: "Install Whoami test service" })).toBeVisible();
  // One variant: no variant step; settings (with Advanced), where and how, check.
  await expect(page.locator('[aria-current="step"]')).toHaveText("Step 1 of 3: Settings");
  for (let i = 0; i < 2; i++) {
    // The hosts arrive with the preview and move the buttons down; a click while they
    // arrive can land beside "Next". Leave step 2 only once they are shown.
    if (i === 1) await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "Next" }).click();
    // One step at a time: the next click only once the step it leads to is shown.
    await expect(page.locator('[aria-current="step"]')).toHaveText(new RegExp(`^Step ${i + 2} of `));
  }
  await expect(page.getByText("No internet access.")).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".flow")).toBeVisible();
  await page.getByRole("button", { name: "Start the sandbox" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  // Back to the list, where the tile shows the way of the job (#473).
  await expect(page).toHaveURL(/#\/apps$/);
  await page.goto("/#/apps?tab=sandboxes");
  await expect(page).toHaveURL(/#\/apps\?filter=sandboxes$/);
  await expect(page.getByTestId("program-tile").filter({ hasText: "Whoami test service" }).getByText(/Sandbox until/)).toBeVisible();
});

test("the security page says where its data comes from, scans when asked and shows what was fixed", async ({ page }) => {
  await page.goto("/#/security");
  const source = page.getByTestId("scan-source");
  await expect(source).toContainText("Vulnerability data:");
  await expect(source).toContainText(/with the data of the service at https:\/\/[\d.]+:8444 \(\d+ hours old\)/);
  await expect(source).not.toContainText("osv.dev");
  await expect(source.getByRole("link", { name: "Change the source" })).toHaveAttribute("href", "#/apps/system");
  const fixed = page.locator("section.card", { has: page.getByRole("heading", { name: "Fixed in the last 30 days" }) });
  await expect(fixed).toContainText("CVE-2026-28190 in curl");
  await expect(fixed).toContainText("fixed");
  await expect(page.locator("section.card", { has: page.getByRole("heading", { name: "Findings by urgency" }) })).not.toContainText("CVE-2026-28190");
  // Asking twice within ten minutes: the second answer says when the next scan can start.
  const scan = page.getByRole("button", { name: "Scan now" });
  await scan.click();
  await expect(source).toContainText(/Last scan (?:now|\d+ seconds? ago)/, { timeout: 15_000 });
  await expect(scan).toBeEnabled();
  await scan.click();
  await expect(source).toContainText(/The next one can start in \d+ minutes/);
});

test("vulnerability data is a system service OpsTend runs: stopped, it says since when, and one job brings it back", async ({ page }) => {
  await page.goto("/#/apps?tab=system");
  const slot = page.getByTestId("slot-vulnerability-data");
  await expect(slot).toContainText("Run by OpsTend");
  const card = page.getByTestId("vulnerability-data");
  await expect(card).toContainText("A vulnerability data service that OpsTend runs");
  await expect(card).toContainText("Fedora");
  await expect(card).not.toContainText("osv.dev");
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  await card.getByRole("button", { name: "Test" }).click();
  await expect(page.getByTestId("vulnerability-test").first()).toContainText("The service answers.");
  await expect(card.getByRole("button", { name: "Read the connection again" })).toBeVisible();
  await expect(card.getByTestId("vulnerability-plain")).toHaveCount(0);

  // Stopped: one job that also removes the application; then everything says since when.
  await card.getByRole("button", { name: "Stop and remove the service" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Remove Advisories");
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.locator("main")).toContainText("Done", { timeout: 30_000 });
  await page.goto("/#/apps?tab=system");
  await expect(card).toContainText("No vulnerability data service", { timeout: 30_000 });
  await expect(card.getByTestId("vulnerability-unavailable")).toContainText(/Vulnerability data unavailable since .+: No vulnerability data service is set up/);
  await expect(slot).toContainText("Not set up");
  await expect(slot).toContainText("Unavailable since");

  // A service of your own that cannot be reached is not saved, and the answer says what to do.
  await page.locator("[name=vulnerability-address]").fill("https://advisories.invalid");
  await page.locator("[name=vulnerability-key]").fill("not-a-real-key");
  await page.getByRole("button", { name: "Test and save" }).click();
  const tried = page.getByTestId("vulnerability-test");
  await expect(tried).toContainText("cannot be used", { timeout: 30_000 });
  await expect(tried).toContainText("Check that the service runs");
  await expect(card).toContainText("No vulnerability data service");
  // Not saved, so it is still typed: leaving would ask.
  await page.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Discard" }).click();

  // Let OpsTend run it again: one job, which waits here for approval until decided.
  await page.getByRole("button", { name: "Prepare" }).click();
  // What it mirrors is named before it runs: what the fleet needs, not every ecosystem.
  await expect(dialog).toContainText("as a system service, mirroring Debian, Alpine");
  await expect(dialog).toContainText("with a key OpsTend makes up and seals at once");
  await expect(dialog).toContainText("has loaded its vulnerability data for the first time");
  await expect(dialog).toContainText("from then on OpsTend trusts only that authority for it");
  await dialog.getByRole("link", { name: "Decide later" }).click();
  await page.goto("/#/apps?tab=system");
  const waiting = page.getByTestId("system-approvals");
  await expect(waiting).toContainText("Set up the vulnerability data service");
  await expect(card.getByTestId("vulnerability-unavailable")).toContainText("waits for your approval");
  await waiting.getByRole("button", { name: "Review and approve" }).click();
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.locator("main")).toContainText("Done", { timeout: 30_000 });
  await page.goto("/#/apps?tab=system");
  await expect(card).toContainText("A vulnerability data service that OpsTend runs", { timeout: 30_000 });
  await expect(card.getByTestId("vulnerability-unavailable")).toHaveCount(0);
  await expect(page.getByTestId("system-approvals")).toHaveCount(0);
  await expect(slot).toContainText("Run by OpsTend");
});

test("the automation settings explain the category for system services, and careful offers its approvals", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  await expect(page.locator('[data-el="automation/areas/system"]')).toContainText("such as the one for vulnerability data");
  const careful = page.locator('[data-el="automation/presets/careful"]');
  await expect(careful).toContainText("also before it sets up the system services for secrets and vulnerability data");
  await careful.click();
  await approveChange(page);
  await expect(page.getByTestId("system-approvals")).toContainText("System services wait for your approval");
  await page.locator('[data-el="automation/presets/balanced"]').click();
  await approveChange(page);
  await expect(page.getByTestId("system-approvals")).toHaveCount(0);
});

test.describe("discovered models", () => {
  // A service worker would answer the mocked requests itself.
  test.use({ serviceWorkers: "block" });

  test("Settings, Inference: a discovered model is verified, then added from the same page", async ({ page }) => {
    const revision = "b".repeat(40);
    const file = (name: string, sha: string) => ({ file: name, size_bytes: 2e9, sha256: sha.repeat(64), pin_state: "pinned", malware_scan: { state: "scanner_disabled", scanner: null } });
    const candidate = {
      repository: "acme/finetune-GGUF", reference: "main", revision, publisher: "acme", license: "apache-2.0",
      checked_at: "2026-12-20T01:00:00Z", state: "fresh", error: null, admission: "pending", admission_reason: "await verification",
      requirements: {}, artifacts: [file("finetune-Q4_K_M.gguf", "1")],
    };
    const discovery = { approved: ["acme/finetune-GGUF"], scanner_ready: false, candidates: [candidate], verification: null as object | null };
    await page.route("**/api/model-table", (route) => route.request().method() === "GET"
      ? route.fulfill({ json: { models: [], battery: null, engines: [{ id: "inference-engine", name: "Inference engine", active: { id: "", profile: "" }, models: {}, discovery }] } })
      : route.continue());
    // The demo has no engine of its own yet: the overview names one, which shows the table.
    await page.route("**/api/model-service", async (route) => {
      const data = await (await route.fetch()).json();
      await route.fulfill({ json: { ...data, engines: [{ id: "inference-engine", name: "Inference engine", adapter: "inference-engine", state: "running", host: null, host_name: null, gpu: false, gpu_name: "", gpu_memory: null, memory_mb: 1024, model: "", model_name: "", context: null, checks: { ok: 0, all: 0 }, speed: null, connected: false }] } });
    });

    // Without rules: candidates are listed, and verifying and adding are closed, with the reason.
    await page.goto("/#/settings?tab=inference");
    const card = page.getByTestId("model-candidate");
    await expect(page.getByTestId("model-candidates")).toContainText("has no scanner rules (YARA-X)");
    await expect(card).toContainText("acme/finetune-GGUF");
    await expect(card).toContainText("not verified");
    await card.getByRole("checkbox", { name: /finetune-Q4_K_M.gguf/ }).check();
    await expect(card.getByRole("button", { name: "Verify the files" })).toBeDisabled();
    await expect(card.getByRole("button", { name: "Add to the model table" })).toHaveCount(0);

    // With rules: verify asks the engine for exactly these files.
    discovery.scanner_ready = true;
    let asked: unknown;
    await page.route("**/api/model-table/admit", async (route) => {
      asked = route.request().postDataJSON();
      discovery.verification = { state: "done", repository: candidate.repository, revision, files: ["finetune-Q4_K_M.gguf"], verified: true, error: null,
        artifacts: [{ sha256: "1".repeat(64), state: "passed", reason: null, malware_scan: { state: "no_findings", rules_version: "2026.12" } }] };
      await route.fulfill({ status: 202, json: {} });
    });
    await page.reload();
    await card.getByRole("checkbox", { name: /finetune-Q4_K_M.gguf/ }).check();
    await card.getByRole("button", { name: "Verify the files" }).click();
    await expect(card.getByTestId("model-verification")).toContainText("YARA-X: no_findings");
    expect(asked).toEqual({ engine: "inference-engine", repository: candidate.repository, revision, files: ["finetune-Q4_K_M.gguf"] });
    await card.getByRole("button", { name: "Add to the model table" }).click();
    await expect(card.getByTestId("model-add").getByRole("textbox", { name: "Hugging Face repository" })).toHaveValue(candidate.repository);
  });
});

test("Inference keeps its setup page on its tile", async ({ page }) => {
  await page.goto("/#/apps");
  await page.locator('[data-testid="program-tile"][data-program="inference"]').getByRole("link", { name: "Set up Inference" }).click();
  await expect(page).toHaveURL(/tab=inference/);
  await expect(page.getByTestId("model-service")).toBeVisible();
});

test("the status line says when the next look is", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.getByTestId("shop-status")).toContainText(/next check at/);
});

test.describe("the network map zooms", () => {
  const transform = (page: import("@playwright/test").Page) =>
    page.locator(".topo .zoomed").evaluate((el) => new DOMMatrix(getComputedStyle(el).transform));

  test("by wheel to the pointer, by drag, by keys and by buttons", async ({ page }) => {
    await page.goto("/#/network/topology");
    const canvas = page.locator(".topo .canvas");
    await canvas.locator("svg").waitFor();
    const box = (await canvas.boundingBox())!;
    const at = { x: box.x + box.width * 0.7, y: box.y + box.height * 0.3 };
    await page.mouse.move(at.x, at.y);
    await page.mouse.wheel(0, -400);
    await expect.poll(async () => (await transform(page)).a).toBeGreaterThan(1.3);
    // The point under the pointer stays where it is.
    const m = await transform(page);
    const px = at.x - box.x, py = at.y - box.y;
    const before = { x: (px - m.e) / m.a, y: (py - m.f) / m.a };
    await page.mouse.wheel(0, -400);
    const m2 = await transform(page);
    expect(m2.a).toBeGreaterThan(m.a);
    expect(Math.abs((px - m2.e) / m2.a - before.x)).toBeLessThan(1);
    expect(Math.abs((py - m2.f) / m2.a - before.y)).toBeLessThan(1);
    // Drag moves, and does not select a machine.
    await page.mouse.move(box.x + 200, box.y + 200);
    await page.mouse.down();
    await page.mouse.move(box.x + 260, box.y + 240, { steps: 5 });
    await page.mouse.up();
    const m3 = await transform(page);
    expect(m3.e - m2.e).toBeGreaterThan(40);
    // Keys
    await canvas.focus();
    await page.keyboard.press("0");
    expect((await transform(page)).a).toBe(1);
    await page.keyboard.press("+");
    expect((await transform(page)).a).toBeGreaterThan(1);
    // Buttons are big enough to touch.
    for (const b of await page.locator(".topo .zoom button").all()) {
      const r = (await b.boundingBox())!;
      expect(r.width).toBeGreaterThanOrEqual(44);
      expect(r.height).toBeGreaterThanOrEqual(44);
    }
    await page.locator(".topo .zoom button", { hasText: /Show all/ }).click();
    expect((await transform(page)).a).toBe(1);
    // A wheel outside the map leaves it alone and the page scrolls.
    const keep = await transform(page);
    await page.mouse.move(box.x + box.width / 2, 20);
    const y0 = await page.evaluate(() => document.querySelector("main")!.scrollTop + window.scrollY);
    await page.mouse.wheel(0, 300);
    expect((await transform(page)).a).toBe(keep.a);
    await expect.poll(() => page.evaluate(() => document.querySelector("main")!.scrollTop + window.scrollY)).toBeGreaterThanOrEqual(y0);
    await page.locator(".topo .zoom button").first().click();
    expect((await transform(page)).a).toBeGreaterThan(keep.a);
  });
});
