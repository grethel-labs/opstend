import { createHmac } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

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

// The tests run in the order of this file, in one worker, against one demo. Not in serial
// mode: that retries a failure by running the whole file again, and the demo does not go
// back (a decision approved by the first test is gone, so the retry fails there).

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
  await row.click();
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

test("a second factor is set up with a code from an authenticator app", async ({ page }) => {
  await page.goto("/#/settings?tab=signin");
  await page.getByLabel("Your password").fill("demo has no password");
  await page.getByRole("button", { name: "Set up" }).click();
  await expect(page.getByRole("img", { name: /QR code/ })).toBeVisible();
  const key = await page.getByTestId("second-factor-key").innerText();
  await page.getByLabel("Code", { exact: true }).fill(totp(key));
  await page.getByRole("button", { name: "Turn on", exact: true }).click();
  await expect(page.getByTestId("recovery-codes")).toContainText("-");
  const recovery = (await page.getByTestId("recovery-codes").innerText()).split("\n")[0];
  await page.getByRole("button", { name: "I have saved them" }).click();
  await expect(page.getByText("10 recovery codes left")).toBeVisible();
  await page.getByLabel("Your password").fill("demo has no password");
  await page.getByLabel("Code", { exact: true }).fill(recovery);
  await page.getByRole("button", { name: "Turn off", exact: true }).click();
  await expect(page.getByRole("button", { name: "Set up" })).toBeVisible();
});

test("an account for another person is added and removed", async ({ page }) => {
  await page.goto("/#/settings?tab=users");
  await page.getByRole("button", { name: "Add an account" }).first().click();
  await page.locator('input[name="new-user-name"]').fill("Vera");
  await page.locator('input[name="new-user-password"]').fill("a long enough password");
  await page.getByRole("dialog").getByRole("button", { name: "Save" }).click();
  const row = page.locator(".item", { hasText: "Vera" });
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
    await outside.selectOption("chosen");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toMatchObject({ enabled: true, outside: ["aa11"] });
    await outside.selectOption("none");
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
  await expect(page.locator('[data-zorec="slot-notifications"]')).toContainText("Run by OpsTend");
  await expect(page.locator('[data-zorec="slot-storage"]')).toContainText("Not possible yet");
  // The demo's ntfy server offers the slot, but no channel points at it; the entry is used.
  await expect(page.locator('[data-zorec="slot-app-push"]')).toContainText("not in use");
  await expect(page.locator('[data-zorec="slot-app-entry"]')).not.toContainText("not in use");
  await expect(page.locator('[data-zorec="slot-backups"]')).toContainText("A copy goes outside the fleet, encrypted, to");
});

test("an application says what happens when its host is gone", async ({ page }) => {
  await page.goto("/#/apps/kuma");
  const choice = page.locator('select[name="recovery-policy"]');
  await expect(choice).toHaveValue("ask");
  await choice.selectOption("automatic");
  await expect(choice).toHaveValue("automatic");
  await choice.selectOption("ask");
});

test("notifications to the phone are set up and tested", async ({ page }) => {
  await page.goto("/#/settings?tab=notifications");
  await page.getByRole("button", { name: "Make a random one" }).click();
  await expect(page.locator('input[name="notifications-topic"]')).toHaveValue(/^opstend-[a-z0-9]{12}$/);
  await page.locator('input[name="notifications-enabled"]').check();
  await page.getByRole("button", { name: "Save and send a test" }).click();
  await expect(page.getByText("Test message sent")).toBeVisible();
});

test("which nodes may decide is chosen with what it means", async ({ page }) => {
  await page.goto("/#/cluster");
  const row = page.getByRole("row", { name: /nuc-c/ });
  await row.getByRole("button", { name: "May nuc-c be a controller?" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("loses its vote");
  await dialog.getByRole("button", { name: "Apply" }).click();
  await expect(row.getByRole("button", { name: "May nuc-c be a controller?" })).toHaveText("No");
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
  await page.goto("/#/apps/mqtt-broker");
  const button = page.getByRole("button", { name: "Apply changes" });
  await expect(button).toBeDisabled();
  await page.locator('input[name="change-allow_anonymous"]').check();
  await button.click();
  await expect(page.getByRole("dialog")).toContainText("allow_anonymous");
  await expect(page.getByRole("dialog")).toContainText("copy of the data");
  await page.getByRole("button", { name: "Cancel" }).click();
});

test("a newer adapter version is offered with what it changes and installed as a job", async ({ page }) => {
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

test("a newer application version is offered and installed as a job", async ({ page }) => {
  await page.goto("/#/updates");
  await expect(page.getByRole("link", { name: /MQTT Broker/ })).toContainText("new image");
  await page.getByRole("link", { name: /Uptime Kuma/ }).click();
  await expect(page.getByText("New major version")).toBeVisible();
  await page.getByRole("button", { name: "Update" }).click();
  await expect(page.getByRole("dialog")).toContainText("copy of its data");
  await page.getByRole("button", { name: "Cancel" }).click();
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

test("whoever leaves while a job is approved stays where they went", async ({ page }) => {
  // The answer to an approval comes late (a short job runs first); by then the person
  // may be on another page, and is not taken away from it to the job.
  let release!: () => void;
  const answered = new Promise<void>((r) => (release = r));
  await page.route("**/api/jobs/*/approve", async (route) => {
    await answered;
    await route.continue();
  });
  await page.goto("/#/apps/kuma");
  await page.getByRole("button", { name: "Back up now" }).click();
  await expect(page.getByRole("dialog")).toContainText("Back up");
  const approval = page.waitForResponse("**/api/jobs/*/approve");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await page.goto("/#/hosts");
  release();
  await approval;
  await page.waitForTimeout(300);
  await expect(page).toHaveURL(/#\/hosts$/);
});

test("an application is installed into a sandbox with isolation preview", async ({ page }) => {
  await page.goto("/#/apps");
  await page.getByTestId("program-tile").filter({ hasText: "Whoami test service" }).getByRole("link", { name: "Install" }).click();
  await expect(page.getByRole("heading", { name: "Install Whoami test service" })).toBeVisible();
  // One variant: no variant step; settings (with Advanced), where and how, check.
  await expect(page.getByRole("listitem").filter({ hasText: /^\d\. / })).toHaveCount(3);
  for (let i = 0; i < 2; i++) {
    // The hosts arrive with the preview and move the buttons down; a click while they
    // arrive can land beside "Next". Leave step 2 only once they are shown.
    if (i === 1) await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "Next" }).click();
    // One step at a time: the next click only once the step it leads to is shown.
    await expect(page.locator('[aria-current="step"]')).toHaveText(new RegExp(`^${i + 2}\\. `));
  }
  await expect(page.getByText("No internet access.")).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".diagram-canvas svg")).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Start the sandbox" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  // Its own job, not a Done of another one the page lists: approving opens it.
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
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
  const slot = page.locator("[data-zorec='slot-vulnerability-data']");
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
  await expect(page.getByRole("cell", { name: /^Set up and repair system services The services/ })).toContainText("such as the one for vulnerability data");
  const careful = page.locator("[data-zorec='preset-careful']");
  await expect(careful).toContainText("also before it sets up the system services for secrets and vulnerability data");
  await careful.click();
  await expect(page.getByTestId("system-approvals")).toContainText("System services wait for your approval");
  await page.locator("[data-zorec='preset-balanced']").click();
  await expect(page.getByTestId("system-approvals")).toHaveCount(0);
});

test("theme toggles to dark and the app stays readable", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Change theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(bg).not.toBe("rgb(243, 246, 245)");
});

test("updates are planned in waves that keep quorum", async ({ page }) => {
  await page.goto("/#/updates");
  await expect(page.getByRole("heading", { name: "Coordinated rollout" })).toBeVisible();
  await expect(page.locator(".steps li").first()).toContainText("canary");
});

test("Zorec opens pages and draws a network path in the side panel", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Ask Zorec" }).click();
  await page.locator("#zorec-q").fill("Open the security");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#\/security/);
  await expect(page.getByText("Opened Security")).toBeVisible();
  await page.locator("#zorec-q").fill("Does laptop-anna reach the printer?");
  await page.keyboard.press("Enter");
  const canvas = page.getByRole("complementary", { name: "Diagram" });
  await expect(canvas).toContainText("Path from laptop-anna to printer");
  await expect(canvas.getByRole("img", { name: /Path from laptop-anna/ })).toBeVisible();
});

test("AI settings show what a permission adds before saving", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  await expect(page.getByText("Zorec works with rules")).toBeVisible();
  await expect(page.getByText("Works without AI")).toBeVisible();
  await page.locator(".cap", { hasText: "Act on its own" }).locator("input").check({ force: true });
  const diff = page.locator(".diff");
  await expect(diff).toContainText("+ Fixes problems at night without waiting for you");
  await expect(page.getByText("Unsaved changes")).toBeVisible();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(diff).toHaveCount(0);
  await expect(page.getByText("gemma4:e2b-it-q4_K_M")).toBeVisible();
});

test("the model search reaches beyond your network only with the permission to send data out", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  const reach = page.getByRole("group", { name: "Models from" });
  const external = page.locator("[name=cap-external]");
  if (await external.isChecked()) await external.uncheck();
  await expect(reach.getByRole("button", { name: "Only my network" })).toHaveAttribute("aria-pressed", "true");
  await expect(reach.getByRole("button", { name: "Also cloud APIs" })).toBeDisabled();
  await expect(page.getByText(/Subscriptions and cloud APIs receive what Zorec asks/)).toBeVisible();
  await external.check();
  await reach.getByRole("button", { name: "My network and subscriptions" }).click();
  await expect(reach.getByRole("button", { name: "My network and subscriptions" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Discard" }).click();
});

test("OpsTend runs the model service for Zorec in one job, and goes back in one", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  const card = page.getByTestId("model-service");
  await card.getByRole("combobox", { name: "Host" }).selectOption({ label: "nuc-c" });
  // The model service of grethel-labs is the default; others meeting the contract may be chosen.
  await expect(card.getByRole("combobox", { name: "Service" })).toHaveValue("inference");
  // Only what fits this host is offered; the largest model meant for work is chosen.
  const chosen = card.getByRole("radio", { name: /Qwen3.5 4B, Q4_K_M · on the CPU/ });
  await expect(chosen).toBeChecked();
  await expect(card.getByRole("radio", { name: /Qwen3 0.6B/ })).not.toBeChecked();
  await expect(card).toContainText("For trying the installation: small and quick, not meant for work.");
  // The GPU image needs a GPU nuc-c does not have: each of its models says why.
  await card.getByRole("combobox", { name: "Service" }).selectOption("inference-vulkan");
  await expect(card).toContainText("No model of the service fits on this host.");
  await card.getByText(/Not possible on this host: 6/).click();
  await expect(card).toContainText("no free gpu device");
  await card.getByRole("combobox", { name: "Service" }).selectOption("inference");
  await expect(chosen).toBeChecked();
  await expect(card.locator("[name=model-service-names]")).toHaveValue("10.20.10.13");
  await expect(card).toContainText("The first start downloads 2.7 GB before the service answers. The job waits up to 76 minutes");

  await card.getByRole("button", { name: "Prepare" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Let OpsTend run the model service");
  await expect(dialog).toContainText("its own checks follow once its first start is complete");
  await expect(dialog).toContainText("has downloaded Qwen3.5 4B, Q4_K_M (2.7 GB) and answers, up to 76 minutes");
  await expect(dialog).toContainText("then let Zorec use qwen3.5-4b");
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator("main")).toContainText("Done", { timeout: 30_000 });

  await page.goto("/#/settings?tab=ai");
  await expect(card).toContainText("Zorec would use this model; AI is off.", { timeout: 15_000 });
  await expect(card.getByRole("link", { name: /Inference · nuc-c/ })).toBeVisible();
  // The list of model sources is read again on its own schedule after the job.
  await expect(page.getByText(/qwen3.5-4b · in your network · 32,768 tokens context/)).toBeVisible({ timeout: 15_000 });

  await card.getByRole("button", { name: "Stop running the model service" }).click();
  await expect(dialog).toContainText("Zorec stops using the model service Inference");
  await expect(dialog).toContainText("Remove Inference");
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.locator("main")).toContainText("Done", { timeout: 30_000 });
  await page.goto("/#/settings?tab=ai");
  await expect(card.getByRole("button", { name: "Prepare" })).toBeVisible({ timeout: 15_000 });
});

test("full automation is one click and can be taken back", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  await page.getByRole("button", { name: /Full automation/ }).click();
  await expect(page.getByRole("button", { name: /Full automation/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: /Balanced/ }).click();
  await expect(page.getByRole("button", { name: /Balanced/ })).toHaveAttribute("aria-pressed", "true");
});

test("when security updates install is chosen next to the maintenance window, with its risk said plainly", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  const card = page.getByTestId("security-updates");
  const modes = card.getByRole("radiogroup", { name: "When security updates install" });
  // The default: known exploited at once, the rest in the window; the threshold is off.
  await expect(modes.getByRole("radio", { name: /Known exploited at once, the rest in the window/ })).toBeChecked();
  const severity = card.locator('select[name="security-min-severity"]');
  const epss = card.locator('select[name="security-min-epss"]');
  await expect(severity).toHaveValue("");
  await expect(epss).toHaveValue("");
  await severity.selectOption("critical");
  await epss.selectOption("0.1");
  await expect(epss.locator("option:checked")).toHaveText("10% chance of being exploited soon");
  await expect(card).toContainText("A reboot that a security update needs is proposed for the maintenance window.");

  await modes.getByRole("radio", { name: /All in the window/ }).check();
  const risk = card.getByRole("note");
  await expect(risk).toContainText("a flaw that attackers already use stays open until the next maintenance window");
  await expect(risk).toContainText("that is protection, not an update");
  await expect(severity).toHaveCount(0); // the threshold belongs to the default
  const axe = await new AxeBuilder({ page }).include('[data-testid="security-updates"]')
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
  expect(axe.violations.map((v) => v.id)).toEqual([]);
  await expect.poll(async () => (await (await page.request.get("/api/policy")).json()).security_updates)
    .toEqual({ timing: "in_window", min_severity: "critical", min_epss: 0.1 });

  await modes.getByRole("radio", { name: /Install at once/ }).check();
  await expect(risk).toHaveCount(0);
  await expect(card).toContainText("unless it would leave too few controllers to decide");
  await page.reload();
  await expect(page.getByTestId("security-updates").getByRole("radio", { name: /Install at once/ })).toBeChecked();

  // Back to the default, for the tests that follow.
  await page.getByTestId("security-updates").getByRole("radio", { name: /Known exploited at once/ }).check();
  await page.getByTestId("security-updates").locator('select[name="security-min-severity"]').selectOption("");
  await page.getByTestId("security-updates").locator('select[name="security-min-epss"]').selectOption("");
  await expect.poll(async () => (await (await page.request.get("/api/policy")).json()).security_updates)
    .toEqual({ timing: "exploited_at_once", min_severity: null, min_epss: null });
});

test("two quick changes of the rules are stored in the order they were made", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  const card = page.getByTestId("security-updates");
  const severity = card.locator('select[name="security-min-severity"]');
  const epss = card.locator('select[name="security-min-epss"]');
  // The first save is slow on its way, as one can be on a real network: sent side by
  // side, the second would overtake it and the older rules would win.
  let sent = 0;
  let stored = 0;
  await page.route("**/api/policy", async (route) => {
    if (route.request().method() === "PUT" && sent++ === 0) await new Promise((done) => setTimeout(done, 1000));
    await route.continue();
  });
  page.on("response", (r) => {
    if (r.request().method() === "PUT" && r.url().endsWith("/api/policy")) stored++;
  });
  const rules = async () => (await (await page.request.get("/api/policy")).json()).security_updates;
  await severity.selectOption("critical");
  await epss.selectOption("0.1");
  await expect.poll(() => stored).toBe(2);
  expect(await rules()).toEqual({ timing: "exploited_at_once", min_severity: "critical", min_epss: 0.1 });

  // Back to the default, for the tests that follow.
  await severity.selectOption("");
  await epss.selectOption("");
  await expect.poll(() => stored).toBe(4);
  expect(await rules()).toEqual({ timing: "exploited_at_once", min_severity: null, min_epss: null });
});

test("a Proxmox server that OpsTend runs on is one machine, with its VMs and containers together", async ({ page }) => {
  await page.goto("/#/infra");
  const rows = page.locator("tr.link", { hasText: "nuc-a" });
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Proxmox VE 9.3.1");
  await expect(page.getByRole("link", { name: "Proxmox clusters" })).toBeVisible();
  // The old link by the Proxmox node's id leads to the same machine.
  await page.goto("/#/hosts/pve%3Ahome%3Anode%3Anuc-a");
  await expect(page.getByTestId("host-kind")).toContainText("Proxmox VE 9.3.1");
  await expect(page).toHaveURL(/hosts\/linux%3Anuc-a/);
  await expect(page.getByText("Proxmox cluster")).toBeVisible();
  await expect(page.locator("tr.link", { hasText: "Proxmox" }).first()).toBeVisible();
});

test("a host console opens beside the host details, grows and keeps its session", async ({ page }) => {
  await page.goto("/#/hosts/linux%3Anuc-c");
  const panel = page.locator(".console-panel");
  await expect(panel).toHaveClass(/closed/);
  await page.getByRole("button", { name: "Open console" }).click();
  await expect(panel).toHaveClass(/compact/);
  await expect(panel.getByText("Connected")).toBeVisible();
  const compact = await panel.boundingBox();
  const term = page.locator(".console-term");
  await term.click();
  await page.keyboard.type("uptime\r");
  await expect(term).toContainText("load average");
  await page.getByRole("button", { name: "Enlarge" }).click();
  await expect(panel).toHaveClass(/expanded/);
  const big = await panel.boundingBox();
  expect(big!.width * big!.height).toBeGreaterThan(compact!.width * compact!.height * 2.5);
  await expect(term).toContainText("load average"); // same session after resizing
  await expect(page.locator(".console-panel .xterm-helper-textarea")).toBeFocused();
  await page.keyboard.type("@zorec why is sensors down?");
  await page.keyboard.press("Enter");
  await expect(term).toContainText("Zorec");
  await page.getByRole("button", { name: "Make smaller" }).click();
  await expect(panel).toHaveClass(/compact/);
  await expect(term).toContainText("load average");
});

test("Zorec runs read-only diagnostics on its own and shows the output", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Ask Zorec" }).click();
  await page.locator("#zorec-q").fill("Why is Sensors down?");
  await page.keyboard.press("Enter");
  const cards = page.getByTestId("zorec-command");
  await expect(cards).toHaveCount(2);
  await expect(cards.first()).toContainText("podman ps -a --filter name=sensors");
  await expect(cards.first()).toContainText("read-only");
  await expect(cards.last()).toContainText("ttyUSB0"); // ran automatically, output in the chat
});

test("command execution is set per mode in the AI settings", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  const row = page.locator(".exec-row", { hasText: "In the chat" });
  await expect(row.getByRole("button", { name: "Read-only on its own" })).toHaveAttribute("aria-pressed", "true");
  await row.getByRole("button", { name: "Everything on its own" }).click();
  await expect(row).toContainText("Everything that is not blocked runs at once");
  await expect(page.getByText("Unsaved changes")).toBeVisible();
});

test("adding a host from a network search takes a few clicks", async ({ page }) => {
  await page.goto("/#/infra");
  await page.getByRole("link", { name: "Add host" }).click();
  await page.getByRole("button", { name: /In my network/ }).click();
  const found = page.getByTestId("candidates");
  await expect(found).toContainText("raspi-cellar");
  await expect(found.locator(".candidate", { hasText: "nuc-c" })).toBeDisabled();
  await found.locator(".candidate", { hasText: "minipc" }).click();
  await expect(page.getByTestId("fingerprint")).toContainText("SHA256:");
  await page.getByRole("button", { name: "Yes, this is my host" }).click();
  await page.locator('input[name="ssh-password"]').fill("one-time-password");
  await page.getByRole("button", { name: "Add the host" }).click();
  await expect(page.getByTestId("task-steps")).toContainText("Connect over SSH");
  await page.getByRole("button", { name: "Open the host" }).click({ timeout: 20_000 });
  await expect(page.getByRole("heading", { name: "minipc" })).toBeVisible();
});

test("Zorec's host links prefill the forms and leave the final action to the admin", async ({ page }) => {
  await page.goto("/#/infra/add?where=lan&address=10.20.10.44&user=lab&name=lab-node");
  await expect(page.getByRole("textbox", { name: "Address or name" })).toHaveValue("10.20.10.44");
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Yes, this is my host" }).click();
  await expect(page.getByRole("textbox", { name: "User name" })).toHaveValue("lab");
  await expect(page.getByRole("textbox", { name: "OpsTend node name" })).toHaveValue("lab-node");
  await expect(page.getByRole("button", { name: "Add the host" })).toBeDisabled();

  await page.goto("/#/cluster?operation=edit&node=node-pi-sensor&name=retitled");
  const edit = page.getByRole("dialog", { name: "Edit pi-sensor" });
  await expect(edit.getByRole("textbox", { name: "OpsTend node name" })).toHaveValue("retitled");
  await edit.getByRole("button", { name: "Create preview" }).click();
  await expect(page.getByRole("dialog", { name: "Rename pi-sensor to retitled" })).toBeVisible();

  await page.goto("/#/cluster?operation=remove&node=node-pi-sensor");
  await expect(page.getByRole("dialog", { name: "Remove pi-sensor from the cluster" })).toBeVisible();
});

test("an external host brings up a VPN, which can then be moved", async ({ page }) => {
  await page.goto("/#/infra/add");
  await page.getByRole("button", { name: /External host/ }).click();
  await page.locator('input[name="external-address"]').fill("10.20.10.57");
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Yes, this is my host" }).click();
  await expect(page.getByTestId("vpn-plan")).toContainText("WireGuard");
  await page.locator('input[name="ssh-password"]').fill("one-time-password");
  await page.getByRole("button", { name: "Add the host" }).click();
  await expect(page.getByTestId("task-steps")).toContainText("Tunnel works", { timeout: 20_000 }); // translated on read;
  await page.getByRole("link", { name: "Show the VPN" }).click({ timeout: 20_000 });
  await expect(page.getByRole("row", { name: /raspi-cellar/ })).toContainText("connected");
  await expect(page.getByRole("combobox", { name: "What raspi-cellar may reach" })).toHaveValue("cluster");
  await page.getByRole("combobox", { name: "What raspi-cellar may reach" }).selectOption("network");
  await expect(page.getByRole("dialog")).toContainText("reach your whole network through the VPN");
  await page.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: "Relocate", exact: true }).click();
  await page.getByTestId("vpn-targets").getByRole("button", { name: "Move here" }).first().click();
  await expect(page.getByRole("dialog")).toContainText("Move the VPN service to");
});

test("two new Proxmox nodes are joined into an HA cluster", async ({ page }) => {
  for (const address of ["10.20.10.31", "10.20.10.32"]) {
    await page.goto("/#/infra");
    await page.getByRole("link", { name: "Add host" }).click();
    await page.getByRole("button", { name: /In my network/ }).click();
    // Wait for the search to finish, as a person would: results appear above the form
    // below and move it. A button that moves while it is pressed gets no click (Firefox).
    await expect(page.getByTestId("candidates")).toContainText("nuc-c");
    await expect(page.getByRole("button", { name: "Search again" })).toBeEnabled();
    await page.getByText("The host is not listed").click();
    await page.locator('input[name="manual-address"]').fill(address);
    await page.locator("select").last().selectOption("proxmox");
    await page.getByRole("button", { name: "Next" }).click();
    await page.getByRole("button", { name: "Yes, this is my host" }).click();
    await page.locator('input[name="pve-password"]').fill("root-password-1");
    await page.getByRole("button", { name: "Add the host" }).click();
    await expect(page.getByRole("button", { name: "Open the host" })).toBeVisible({ timeout: 20_000 });
  }
  await page.goto("/#/infra/clusters");
  await expect(page.getByText("Cluster home")).toBeVisible();
  await page.getByRole("button", { name: "Join into an HA cluster" }).click();
  for (const field of await page.locator('input[type="password"]').all()) await field.fill("root-password-1");
  await page.getByRole("button", { name: "Check", exact: true }).click();
  await expect(page.getByTestId("preflight")).toContainText("High availability needs 3 votes");
  await page.getByRole("button", { name: "Create the cluster" }).click();
  await expect(page.getByTestId("task-steps")).toContainText("behind one connection", { timeout: 20_000 });
});

test("a guest shows whether it can fail over and turns HA on as a job", async ({ page }) => {
  await page.goto("/#/guests/pve%3Ahome%3A101");
  await expect(page.getByTestId("ha-card")).toContainText("shared storage");
  await page.getByRole("button", { name: "Turn on" }).click();
  await expect(page.getByRole("dialog")).toContainText("highly available");
});

test("a running application moves to another host with a fixed address", async ({ page }) => {
  await page.goto("/#/apps/mqtt-broker");
  await page.getByRole("button", { name: "Move to another host" }).click();
  const dialog = page.getByTestId("move-dialog");
  await expect(dialog).toContainText("Fixed address");
  await dialog.locator('input[name="move-host"]:not([disabled])').first().check();
  await dialog.locator('input[name="fixed-address"]').fill("10.20.10.60/24");
  await page.getByRole("button", { name: "Create preview" }).click();
  await expect(page.getByRole("dialog")).toContainText(" to ");
  await expect(page.getByRole("dialog")).toContainText("short interruption");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
});

test("Zorec's face follows what happens", async ({ page }) => {
  await page.goto("/#/");
  const corner = page.getByRole("button", { name: "Ask Zorec" });
  // The demo has open problems: the corner button says so with its face.
  await expect(corner).toHaveAttribute("data-mood", /^(critical|warning|offline)$/);
  await expect(corner.locator("svg.zorec-mascot")).toHaveAttribute("data-mood", /critical|warning|offline/);
  await corner.click();
  const face = page.getByTestId("zorec-gesture");
  await expect(face).toHaveAttribute("data-gesture", /listening|setup/);
  await page.locator("#zorec-q").fill("What will the weather be tomorrow?");
  await page.keyboard.press("Enter");
  await expect(face).toHaveAttribute("data-gesture", "missing-data");
  await page.locator("#zorec-q").fill("W");
  await expect(face).toHaveAttribute("data-gesture", "listening");
});

test("every face of Zorec is shown side by side with its meaning", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  const gallery = page.getByTestId("gesture-gallery");
  await gallery.getByText(/Show all 28/).click();
  await expect(gallery.locator("[data-gesture-name]")).toHaveCount(18);
  await expect(gallery.locator("[data-mood-name]")).toHaveCount(10);
  await expect(gallery).toContainText("it dozes off");
});

test.describe("first start", () => {
  // The installed app's service worker would answer instead of the simulated node.
  test.use({ serviceWorkers: "block" });

  test("a fresh node offers a new OpsTend or connecting to an existing one", async ({ page }) => {
    let joined = false;
    const sent: Record<string, unknown>[] = [];
    await page.route("**/api/session", (route) => route.fulfill({
      json: joined
        ? { user: null, setup: false, joining: false, demo: false, version: "1.0.0" }
        : { user: null, setup: true, joining: false, needs_code: true, node: { name: "pi-2", address: "10.0.0.9" }, demo: false, version: "1.0.0" },
    }));
    await page.route("**/api/setup/join", (route) => {
      sent.push(route.request().postDataJSON());
      joined = true;
      return route.fulfill({ json: { restarting: true } });
    });
    // The installer's link carries the setup code, which leaves the address bar at once.
    await page.goto("/#/setup?code=ABCD-EFGH-JKMN");
    await expect(page.getByText("pi-2 (10.0.0.9) is ready")).toBeVisible();
    await expect(page).not.toHaveURL(/code=/);
    await page.getByRole("button", { name: /Connect to my existing OpsTend/ }).click();
    await expect(page.locator('input[name="setup-code"]')).toHaveCount(0);
    await page.locator('textarea[name="connection-code"]').fill("opstend1.abc.def.ghi");
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(page.getByText("Sign in", { exact: false }).first()).toBeVisible({ timeout: 15_000 });
    expect(sent).toEqual([{ code: "ABCD-EFGH-JKMN", connection_code: "opstend1.abc.def.ghi", name: "" }]);
  });

  test("first setup offers OpenBao and selects Directory by default", async ({ page }) => {
    const sent: Record<string, unknown>[] = [];
    await page.route("**/api/session", (route) => route.fulfill({
      json: { user: null, setup: true, joining: false, needs_code: false, node: { name: "pi-2", address: "10.0.0.9" }, demo: false, version: "1.0.0" },
    }));
    await page.route("**/api/setup", (route) => {
      sent.push(route.request().postDataJSON());
      return route.fulfill({ json: { ok: true } });
    });
    await page.goto("/#/setup");
    await page.getByRole("button", { name: /A new OpsTend/ }).click();
    const secrets = page.getByTestId("setup-secrets");
    await expect(secrets).toContainText("OpsTend runs its secrets service, OpenBao");
    await page.locator('input[name="own-vault"]').check();
    await expect(secrets).toContainText("Nothing is installed");
    const directory = page.getByLabel("Linux directory, DNS and certificates");
    await expect(directory).toHaveValue("directory");
    await directory.selectOption("disabled");
    await page.locator('input[name="username"]').fill("admin");
    await page.locator('input[name="new-password"]').fill("a long password 1");
    await page.locator('input[name="repeat-password"]').fill("a long password 1");
    await page.getByRole("button", { name: "Create account" }).click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0]).toMatchObject({ username: "admin", secrets: "own", directory: "disabled" });
  });

  test("a fresh node restores OpsTend from its copy outside the fleet", async ({ page }) => {
    let restored = false;
    const looked: Record<string, unknown>[] = [];
    const sent: Record<string, unknown>[] = [];
    await page.route("**/api/session", (route) => route.fulfill({
      json: restored
        ? { user: null, setup: false, joining: false, demo: false, version: "1.0.0" }
        : { user: null, setup: true, joining: false, needs_code: true, node: { name: "new-1", address: "10.0.0.9" }, demo: false, version: "1.0.0" },
    }));
    await page.route("**/api/setup/outside/copies", (route) => {
      const body = route.request().postDataJSON();
      looked.push(body);
      if (body.password !== "repo-pass") return route.fulfill({ status: 422, json: { detail: "The repository password is wrong. Use the one OpsTend showed when the storage was set up." } });
      return route.fulfill({ json: [
        { snapshot: "bb22".repeat(16), time: "2026-12-04T02:00:00+00:00", name: "opstend-state-20261204T020000Z.opr", bytes: 52_000 },
        { snapshot: "aa11".repeat(16), time: "2026-12-01T02:00:00+00:00", name: "opstend-state-20261201T020000Z.opr", bytes: 2_400_000 },
      ] });
    });
    await page.route("**/api/setup/outside", (route) => {
      const body = route.request().postDataJSON();
      sent.push(body);
      if (body.recovery_code !== "RIGHT-CODE") return route.fulfill({ status: 422, json: { detail: "The recovery code does not open this copy. Check it; a copy needs the code that was current when it was made." } });
      restored = true;
      return route.fulfill({ json: { restarting: true, node: "a", created: "2026-12-04T02:00:00+00:00", cancelled_jobs: 0 } });
    });
    await page.goto("/#/setup?code=ABCD-EFGH-JKMN");
    await page.getByRole("button", { name: /Restore my OpsTend/ }).click();
    await page.locator('input[name="storage-endpoint"]').fill("https://s3.example.com");
    await page.locator('input[name="storage-bucket"]').fill("copies");
    await page.locator('input[name="storage-access_key"]').fill("AKEY");
    await page.locator('input[name="storage-secret_key"]').fill("SKEY");
    const look = page.getByRole("button", { name: "Look for copies" });
    await expect(look).toBeDisabled();
    await page.locator('input[name="storage-password"]').fill("wrong");
    await look.click();
    await expect(page.getByText("The repository password is wrong")).toBeVisible();
    await page.locator('input[name="storage-password"]').fill("repo-pass");
    await look.click();
    const copies = page.getByTestId("restore-copies");
    await expect(copies.getByRole("radio")).toHaveCount(2);
    await expect(copies.getByRole("radio").first()).toBeChecked();
    await expect(copies).toContainText("51 KiB");
    await expect(copies).toContainText("2.3 MiB");
    const restore = page.getByRole("button", { name: "Restore", exact: true });
    await expect(restore).toBeDisabled();
    await page.locator('input[name="recovery-code"]').fill("WRONG-CODE");
    await restore.click();
    await expect(page.getByText("The recovery code does not open this copy")).toBeVisible();
    await page.locator('input[name="recovery-code"]').fill("RIGHT-CODE");
    await restore.click();
    await expect(page.getByText("Restoring …")).toBeVisible();
    await expect(page.getByText("Sign in", { exact: false }).first()).toBeVisible({ timeout: 15_000 });
    expect(looked.at(-1)).toMatchObject({ code: "ABCD-EFGH-JKMN", password: "repo-pass", access_key: "AKEY", secret_key: "SKEY", target: { kind: "s3", endpoint: "https://s3.example.com", bucket: "copies", prefix: "opstend" } });
    expect(sent.at(-1)).toMatchObject({ code: "ABCD-EFGH-JKMN", password: "repo-pass", snapshot: "bb22".repeat(16), recovery_code: "RIGHT-CODE", take_over: "" });
  });
});

test("the cluster page hands out a connection code and the search finds a waiting OpsTend", async ({ page }) => {
  await page.goto("/#/cluster");
  await page.getByRole("button", { name: "Connect a node" }).click();
  await expect(page.getByTestId("connect-node")).toContainText("Connect to my existing OpsTend");
  await expect(page.getByTestId("connect-node").getByTestId("copy-value").first()).toContainText("opstend1.");
  await page.goto("/#/infra/add");
  await page.getByRole("button", { name: /In my network/ }).click();
  await page.getByTestId("candidates").locator(".candidate", { hasText: "storeroom" }).click();
  await page.getByRole("button", { name: "Yes, this is my host" }).click();
  await page.locator('input[name="setup-code"]').fill("ABCD-EFGH-JKMN");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByTestId("task-steps")).toContainText("storeroom is healthy", { timeout: 20_000 });
});

test("API tokens are shown once and can be revoked", async ({ page }) => {
  await page.goto("/#/settings?tab=api");
  await page.locator('input[name="token-name"]').fill("backup-script");
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.getByTestId("new-token").getByTestId("copy-value")).toContainText("ot_");
  await page.getByRole("button", { name: "I saved it" }).click();
  const row = page.locator(".item", { hasText: "backup-script" });
  await expect(row).toContainText("Operate");
  await row.getByRole("button", { name: "Revoke" }).click();
  await expect(row).toHaveCount(0);
});

test("an AI program gets its own access, which cannot be an administrator", async ({ page }) => {
  await page.goto("/#/settings?tab=api");
  const rights = page.locator('select[name="token-role"]');
  await rights.selectOption("admin");
  await page.locator('select[name="token-kind"]').selectOption("ai");
  await expect(rights.locator("option")).toHaveText(["Look only", "Look and prepare changes (you approve them)"]);
  await page.locator('input[name="token-name"]').fill("assistant");
  await page.getByRole("button", { name: "Create token" }).click();
  const shown = page.getByTestId("new-token");
  await expect(shown.getByTestId("copy-value").first()).toContainText("ot_");
  await expect(shown).toContainText("claude mcp add --transport http opstend");
  await expect(shown).toContainText("/mcp");
  await page.getByRole("button", { name: "I saved it" }).click();
  const row = page.locator(".item", { hasText: "assistant" });
  await expect(row).toContainText("AI access");
  await row.getByRole("button", { name: "Revoke" }).click();
  await expect(row).toHaveCount(0);
});

test("Hermes Agent gets an AI access that looks, and the steps to paste", async ({ page }) => {
  await page.goto("/#/settings?tab=api");
  const card = page.getByTestId("agent-systems");
  await expect(card.locator('select[name="agent-role"]')).toHaveValue("viewer");
  await card.getByRole("button", { name: "Connect Hermes Agent" }).click();
  const steps = page.getByTestId("hermes-steps");
  await expect(steps).toContainText("OPSTEND_TOKEN=ot_");
  await expect(steps).toContainText("1. Put the token");
  await expect(steps).toContainText("mcp_servers:");
  await expect(steps).toContainText('Authorization: "Bearer ${OPSTEND_TOKEN}"');
  await expect(steps).toContainText("a2a_agents:");
  await expect(steps).toContainText("opstend-hermes-plugin.tar.gz");
  await page.getByRole("button", { name: "I saved it" }).click();
  const row = page.locator(".item", { hasText: "hermes" });
  await expect(row).toContainText("AI access");
  await expect(row).toContainText("Look only");
  await row.getByRole("button", { name: "Revoke" }).click();
  await expect(row).toHaveCount(0);
});

test("Paperclip gets an AI access that looks, and the steps for the connector", async ({ page }) => {
  await page.goto("/#/settings?tab=api");
  const card = page.getByTestId("agent-systems");
  await card.getByRole("button", { name: "Connect Paperclip" }).click();
  const steps = page.getByTestId("paperclip-steps");
  await expect(steps).toContainText("1. On the machine that runs Paperclip");
  await expect(steps).toContainText("OPSTEND_TOKEN_FILE=/etc/opstend-paperclip/token");
  await expect(steps).toContainText("opstend_paperclip.py");
  await page.getByRole("button", { name: "I saved it" }).click();
  const row = page.locator(".item", { hasText: "paperclip" });
  await expect(row).toContainText("Look only");
  await row.getByRole("button", { name: "Revoke" }).click();
  await expect(row).toHaveCount(0);
});

test("an external host can use your own VPN instead", async ({ page }) => {
  await page.goto("/#/infra/add");
  await page.getByRole("button", { name: /External host/ }).click();
  await page.locator('input[name="external-address"]').fill("100.92.14.7");
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Yes, this is my host" }).click();
  await page.locator('input[value="wireguard"]').check();
  const add = page.getByRole("button", { name: "Add the host" });
  await page.locator('input[name="ssh-password"]').fill("one-time-password");
  await page.locator('textarea[name="wireguard-config"]').fill("[Interface]\nPrivateKey = " + "A".repeat(43) + "=\nAddress = 10.8.0.2/24\nPostUp = id\n[Peer]\nPublicKey = " + "B".repeat(42) + "A=\nAllowedIPs = 0.0.0.0/0\n");
  await add.click();
  await expect(page.locator(".banner.warn")).toContainText("PostUp");
  await page.locator('input[value="connected"]').check();
  await add.click();
  await expect(page.getByTestId("task-steps")).toContainText("Both directions work", { timeout: 20_000 });
});

test("local network access for an application is an explicit choice", async ({ page }) => {
  await page.goto("/#/apps/kuma");
  await expect(page.getByText("May reach devices in your local network.", { exact: false })).toBeVisible();
  await page.goto("/#/apps/mqtt-broker");
  await expect(page.getByText("Cannot reach this host or your local network", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Change", exact: true }).click();
  await expect(page.locator('input[name="lan-access"]')).toHaveCount(0);
  await page.getByRole("dialog").getByText("The whole internet").click();
  await expect(page.locator('input[name="lan-access"]')).not.toBeChecked();
});

test("public access shows what is published, who may open it and what OpsTend last saw", async ({ page }) => {
  await page.goto("/#/settings?tab=entry");
  await expect(page.getByTestId("entry-provider")).toHaveText("Caddy, run by OpsTend");
  await expect(page.getByText("asks people to sign in first at the service Users and sign-in", { exact: false }).first()).toBeVisible();
  await expect(page.getByTestId("entry-node-edge-01")).toContainText("Let's Encrypt");
  const open = page.getByTestId("entry-status.workshop.example");
  await expect(open).toContainText("open to everyone");
  await expect(open).toContainText("DNS points to the entry");
  await expect(open).toContainText("Certificate valid until");
  const limited = page.getByTestId("entry-push.workshop.example");
  await expect(limited).toContainText("limited");
  await expect(limited).toContainText("only for");
  // The same list on the network page, for everyone who may look.
  await page.goto("/#/network");
  const card = page.locator("section", { has: page.getByRole("heading", { name: "Public entries" }) });
  await expect(card.getByTestId("entry-push.workshop.example")).toBeVisible();
  await expect(card.getByRole("button", { name: "Withdraw" })).toHaveCount(0);
});

test("a port of a virtual machine is published from its page, and a TCP port is forwarded", async ({ page }) => {
  await page.goto("/#/guests/pve%3Ahome%3A101");
  await page.getByTestId("publish-port").click();
  const form = page.getByTestId("publish-form");
  await expect(form.locator('select[name="publish-target"]')).toHaveValue("pve:home:101");
  await form.locator('input[name="publish-target-port"]').fill("8096");
  await form.locator('input[name="publish-hostname"]').fill("media.workshop.example");
  // Without a sign-in service, the form says what would ask people to sign in first.
  await expect(form).toContainText("no sign-in service runs");
  await form.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("Publish media (VM 101), port 8096 under media.workshop.example");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/settings?tab=entry");
  await expect(page.getByTestId("entry-media.workshop.example")).toContainText("media (VM 101), port 8096");

  // TCP: no certificate and no sign-in, so it is opened to everyone only knowingly.
  await page.getByTestId("publish").click();
  const tcp = page.getByTestId("publish-form");
  await tcp.locator('select[name="publish-kind"]').selectOption("guest");
  await tcp.locator('select[name="publish-target"]').selectOption("pve:home:104");
  await tcp.getByText("TCP port, forwarded as it is").click();
  await tcp.locator('input[name="publish-target-port"]').fill("25565");
  await tcp.locator('input[name="publish-hostname"]').fill("game.workshop.example");
  await expect(tcp.locator('input[name="publish-open"]')).toBeVisible();
  await tcp.locator('input[name="publish-open"]').check();
  await tcp.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("Forward TCP port 25565 of the entry to control-a (container 104), port 25565 - open to everyone");
});

test("an application is published under a name after its checks, withdrawn and published again", async ({ page }) => {
  await page.goto("/#/apps/kuma");
  const card = page.locator("section", { has: page.getByRole("heading", { name: "Public entries" }) });
  await expect(card.getByTestId("entry-status.workshop.example")).toBeVisible();
  await card.getByTestId("add-entry").click();
  const name = card.locator('input[name="entry-hostname"]');
  await name.fill("*.workshop.example");
  await card.getByRole("button", { name: "Check the name" }).click();
  await expect(card.getByTestId("preflight")).toContainText("stands for many names");
  await name.fill("kuma.workshop.example");
  await card.getByRole("button", { name: "Check the name" }).click();
  await expect(card.getByTestId("preflight")).toContainText("points to the entry");
  await expect(card.getByTestId("preflight")).not.toContainText("failed");
  await card.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("Publish Uptime Kuma under");
  await expect(page.getByRole("dialog")).toContainText("open to everyone who knows the name");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });

  await page.goto("/#/apps/kuma");
  const made = card.getByTestId("entry-kuma.workshop.example");
  await expect(made).toContainText("open to everyone");
  await expect(page.getByText("Reachable through the public entry under", { exact: false })).toBeVisible();
  await made.getByRole("button", { name: "Withdraw" }).click();
  await expect(page.getByRole("dialog")).toContainText("kuma.workshop.example");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });

  await page.goto("/#/apps/kuma");
  await expect(made).toContainText("withdrawn");
  await expect(made.getByRole("button", { name: "Publish again" })).toBeVisible();
  await made.getByRole("button", { name: "Remove" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps/kuma");
  await expect(card.getByTestId("entry-status.workshop.example")).toBeVisible();
  await expect(made).toHaveCount(0);
});

test("Caddy runs from an image of one's own, named by its digest, and from OpsTend's again", async ({ page }) => {
  const own = `registry.workshop.example/ops/caddy@sha256:${"5e".repeat(32)}`;
  await page.goto("/#/settings?tab=entry");
  const card = page.getByTestId("entry-node-edge-01");
  await expect(page.getByTestId("entry-image-edge-01")).toContainText("Caddy 2.11.9");
  await expect(page.getByTestId("entry-image-edge-01")).toContainText("the image OpsTend provides");
  await card.getByRole("button", { name: "Change the image" }).click();
  await expect(card).toContainText("Updates of this image are yours");
  // A tag alone can point to another image tomorrow: refused, with the reason.
  await card.locator('input[name="entry-new-image"]').fill("registry.workshop.example/ops/caddy:2");
  await card.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("Name the image by its digest");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await card.locator('input[name="entry-new-image"]').fill(own);
  await card.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("from your own image");
  await expect(page.getByRole("dialog")).toContainText("copy of its data");
  await expect(page.getByRole("dialog")).toContainText("OpsTend offers no updates");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });

  await page.goto("/#/settings?tab=entry");
  await expect(page.getByTestId("entry-image-edge-01")).toContainText("your own image");
  await expect(page.getByTestId("entry-image-edge-01")).toContainText(own);
  await expect(card).toContainText("OpsTend offers no updates for an image of your own");
  await expect(page.getByTestId("entry-status.workshop.example")).toContainText("open to everyone");
  await card.getByRole("button", { name: "Change the image" }).click();
  await card.getByRole("button", { name: "Use the image OpsTend provides" }).click();
  await expect(page.getByRole("dialog")).toContainText("the image OpsTend provides again");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/settings?tab=entry");
  await expect(page.getByTestId("entry-image-edge-01")).toContainText("the image OpsTend provides");

  // The shop sends people here instead of installing the entry like an application.
  await page.goto("/#/apps");
  const caddy = page.getByTestId("program-tile").filter({ hasText: "Caddy" });
  await expect(caddy.getByRole("link", { name: "Set up public access" })).toBeVisible();
  await expect(caddy.getByRole("link", { name: "Install" })).toHaveCount(0);
});

test("without an entry nothing is published, and setting one up is one job", async ({ page }) => {
  await page.goto("/#/settings?tab=entry");
  await page.getByTestId("entry-node-edge-01").getByRole("button", { name: "Remove this entry" }).click();
  await expect(page.getByRole("dialog")).toContainText("stop answering");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });

  await page.goto("/#/apps/kuma");
  await expect(page.getByTestId("no-entry")).toContainText("reachable in the local network only");
  await page.getByRole("link", { name: "Set up public access" }).click();
  await expect(page.getByTestId("entry-provider")).toHaveText("Nothing is published");
  await expect(page.getByRole("button", { name: "I run a reverse proxy myself" })).toBeVisible();

  // Caddy on a chosen host, with a certificate authority of one's own.
  const form = page.locator("section", { has: page.getByRole("heading", { name: "Run the public entry" }) });
  await expect(form).toContainText("forward TCP ports 80 and 443");
  await form.locator('select[name="entry-host"]').selectOption({ label: "edge-01 (203.0.113.10)" });
  await form.getByText("Another authority that speaks ACME").click();
  await form.locator('input[name="entry-directory"]').fill("https://ca.workshop.example/acme/acme/directory");
  await form.locator('input[name="entry-addresses"]').fill("203.0.113.10");
  // OpsTend's image is the default; an image of one's own is a choice of the same form.
  await expect(form.getByText("The image OpsTend provides")).toBeVisible();
  await form.getByText("An image of my own").click();
  await form.locator('input[name="entry-image"]').fill(`registry.workshop.example/ops/caddy@sha256:${"5e".repeat(32)}`);
  await form.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("Public entry");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 30_000 });

  await page.goto("/#/settings?tab=entry");
  await expect(page.getByTestId("entry-provider")).toHaveText("Caddy, run by OpsTend");
  await expect(page.getByTestId("entry-node-edge-01")).toContainText("ca.workshop.example");
  await expect(page.getByTestId("entry-image-edge-01")).toContainText("your own image");
  await expect(page.getByTestId("entry-status.workshop.example")).toContainText("open to everyone");
  await expect(page.getByRole("heading", { name: "Run a second entry" })).toBeVisible();
});

test("ids taken from the address stay inside their own API path", async ({ page }) => {
  const asked: string[] = [];
  page.on("request", (r) => asked.push(new URL(r.url()).pathname));
  await page.goto("/#/apps/write?from=jellyfin");
  await expect(page.locator('textarea[name="adapter-yaml"]')).toHaveValue(/^id: jellyfin$/m);
  // A crafted link cannot make the app read another endpoint with the visitor's session.
  await page.goto("/#/apps/write?from=..%2Ftokens");
  await expect.poll(() => asked).toContain("/api/catalog/..%2Ftokens/yaml");
  for (const [view, api] of [["jobs", "jobs"], ["apps", "workloads"], ["apps/builds", "adapter-builds"], ["apps/install", "catalog"]]) {
    await page.goto(`/#/${view}/..%2Ftokens`);
    await expect.poll(() => asked).toContain(`/api/${api}/..%2Ftokens`);
  }
  expect(asked).not.toContain("/api/tokens");
  expect(asked).not.toContain("/api/tokens/yaml");
});

test("software comparison shows proprietary editions with vendor and license sources", async ({ page }) => {
  await page.goto("/#/apps?tab=discovery");
  await page.getByLabel("Search the catalog").fill("plex");
  await page.getByLabel("Include proprietary alternatives").check();
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText("Plex Media Server", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "License terms" })).toHaveAttribute("href", /plex-terms-of-service/);
  await expect(page.getByRole("link", { name: "Analyze repository" })).toHaveCount(0);
});

test("an identity service plan fills sign-in details while role settings need review", async ({ page }) => {
  await page.goto("/#/settings?tab=users");
  const card = page.getByTestId("oidc-settings");
  const callback = await card.locator("code").first().innerText();
  await page.getByText("Fill from an identity plan", { exact: true }).click();
  await page.getByLabel("Identity plan (JSON)").fill(JSON.stringify({
    service: "identity", operation: "plan", result: "planned", plan: { applications: [{
      slug: "opstend", mode: "oidc", enabled: true, callback,
      issuer: "https://identity.example/application/o/opstend/", audience: "new-id",
      scopes: ["openid", "profile", "email"], optional_scopes: ["groups"],
    }] },
  }));
  await page.getByRole("button", { name: "Fill settings" }).click();
  await expect(card.getByRole("checkbox", { name: "Offer it on the sign-in page" })).not.toBeChecked();
  await expect(card.getByLabel("Client id")).toHaveValue("new-id");
  await expect(card.getByLabel("Groups that become administrators")).toHaveValue("");
  await page.reload();
  await expect(page.getByTestId("oidc-settings").getByLabel("Client id")).not.toHaveValue("new-id");
});

test("Settings, Inference: one choice installs an engine and the gateway, and the tab shows both", async ({ page }) => {
  await page.goto("/#/settings?tab=inference");
  const card = page.getByTestId("model-service");
  const form = card.getByTestId("inference-setup");
  await form.getByRole("combobox", { name: "Host" }).selectOption({ label: "host-b" });
  // Only what fits nuc-c is offered, each with its speed and context; the 4B model is chosen.
  const chosen = form.getByRole("radio", { name: /Qwen3.5 4B, Q4_K_M · on the CPU/ });
  await expect(chosen).toBeChecked();
  await expect(form).toContainText(/about \d+ tokens\/s/);
  await form.getByText(/Not possible on this host/).click();
  await expect(form).toContainText(/It needs \d+ MB of memory on the GPU; 85 % of what is free there is \d+ MB\./);
  await expect(form.getByTestId("inference-plan")).toContainText("installs the engine for Qwen3.5 4B, Q4_K_M and the AI gateway on host-b, connects them");
  // The gateway alone stays possible, and says what it lacks without an engine.
  await card.getByText("Other ways: the AI gateway alone, or engine and gateway in one application").click();
  await card.getByRole("radio", { name: "Another host or an external provider" }).check();
  await expect(card.getByTestId("gateway-without-engine")).toBeVisible();

  await form.getByRole("button", { name: "Prepare" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Run Qwen3.5 4B, Q4_K_M for Zorec");
  await expect(dialog).toContainText("Deploy Inference engine (CPU) on host-b");
  await expect(dialog).toContainText("Deploy AI gateway (engines elsewhere) on host-b");
  await expect(dialog).toContainText("then let Zorec use local:qwen3.5-4b");
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  // The whole job, not the first of its steps: each finished step says "Done" too, while
  // the gateway may still be starting and Zorec not yet connected to it.
  await page.waitForURL(/#\/jobs\/[^/?]+$/);
  const jobId = decodeURIComponent(new URL(page.url()).hash.split("/").pop() ?? "");
  await expect.poll(async () => (await (await page.request.get(`/api/jobs/${jobId}`)).json()).job.state, { timeout: 60_000 }).toBe("succeeded");

  await page.goto("/#/settings?tab=inference");
  const engine = card.getByTestId("engine-card");
  await expect(engine).toContainText("Qwen3.5 4B, Q4_K_M", { timeout: 15_000 });
  await expect(engine).toContainText("host-b");
  await expect(engine).toContainText(/Checks \d+\/\d+/);
  await expect(card.getByTestId("gateway-card")).toContainText("AI gateway (engines elsewhere)");
  await expect(card).toContainText("Zorec would use this model; AI is off.");
  await expect(card.getByRole("heading", { name: "Add a model" })).toBeVisible();
  // The live model table: every model of it, and the way to add one from Hugging Face.
  const models = card.getByTestId("model-table");
  await expect(models.getByTestId("model-row").filter({ hasText: "qwen4-35b-a3b" }).first()).toBeVisible();
  await expect(models).toContainText("suggested by the release");
  await models.getByRole("button", { name: "Add from Hugging Face" }).click();
  await expect(models.getByTestId("model-add").getByRole("textbox", { name: "Hugging Face repository" })).toBeVisible();
});

test("the shop shows Inference as one program and installs a variant of it", async ({ page }) => {
  await page.goto("/#/apps");
  const tiles = page.getByTestId("program-tile");
  await expect(tiles.filter({ hasText: "Local models, subscriptions and cloud providers" })).toHaveCount(1);
  await expect(page.locator('[data-program^="inference"]')).toHaveCount(1);
  await page.locator('[data-program="inference"]').getByRole("link", { name: "Install" }).click();
  await expect(page.getByTestId("variant-step")).toBeVisible();
  await expect(page.getByTestId("variant-choice").filter({ hasText: "GPU" }).first()).toBeVisible();
});

test("a step whose copy did not work shows what stopped and the last lines of its log", async ({ page }) => {
  const log = Array.from({ length: 200 }, (_, i) => `line ${i}`).join("\n") + "\nPermissionError: [Errno 13] Permission denied";
  const job = {
    id: "trialfailed", title: "Mirror Ubuntu in the vulnerability data service too", category: "system", target: "workload/advisories",
    reason: "", requested_by: "system", state: "failed", fingerprint: "f", approved_by: "policy", term: 1, idempotency_key: "k",
    created_at: "2026-12-12T09:14:58Z", updated_at: "2026-12-12T09:16:27Z", not_before: null, urgent: false, message: "", zorec_summary: null,
    steps: [{
      action: "workload.configure", params: { workload: "advisories" }, title: "", effect: "Change settings", state: "failed",
      error: "With these settings it did not work on a copy of the data, so nothing was changed: Not stable: server stopped or restarted. Log of server: PermissionError: [Errno 13] Permission denied",
      started_at: null, finished_at: null,
      output: { trial: { containers: [{ service: "server", status: "exited", exit: 1, restarts: 1, oom: false, memory_mb: 1024, log }] } },
    }],
  };
  await page.route("**/api/jobs/trialfailed", (route) => route.fulfill({ json: { job, events: [] } }));
  await page.goto("/#/jobs/trialfailed");
  const kept = page.getByTestId("trial-containers");
  // The page waits for the session first, which a busy demo can answer slowly.
  await expect(kept).toContainText("server", { timeout: 15_000 });
  await expect(kept).toContainText("exit code 1");
  await expect(kept.locator("pre")).toContainText("PermissionError: [Errno 13] Permission denied");
  await expect(kept.locator("pre")).toContainText("line 0");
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

test("an update that failed says why on its tile, and the status line says when it looks next", async ({ page }) => {
  await page.goto("/#/apps");
  const band = page.locator('[data-testid="program-tile"][data-program="demo-ntfy"]').getByTestId("update-band");
  await expect(band).toHaveAttribute("data-state", "failed");
  await expect(band.locator(".band-detail")).toHaveText("The trial on a copy did not pass its checks.");
  await expect(page.getByTestId("shop-status")).toContainText(/next check at/);
});
