import { createHmac } from "node:crypto";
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

test("storage outside the fleet is set up, with an honest warning until then", async ({ page }) => {
  await page.goto("/#/settings?tab=offsite");
  await expect(page.getByText("Backups only exist on your own machines.")).toBeVisible();
  await page.getByRole("button", { name: "Set up storage" }).click();
  await page.getByRole("button", { name: "SFTP" }).click();
  await expect(page.locator('[name="offsite-host_key"]')).toBeVisible();
  await page.locator('[name="offsite-host"]').fill("backup.example.com");
  await page.locator('[name="account-password"]').fill("the demo asks for none");
  await page.getByRole("button", { name: "Check and save" }).click();
  await expect(page.getByText("The demo does not connect to any storage.")).toBeVisible();
});

test("system services and applications are told apart", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.locator("tr.role-system", { hasText: "ntfy" })).toContainText("System service");
  await expect(page.locator("tr.role-app", { hasText: "Uptime Kuma" })).toBeVisible();
  await page.goto("/#/apps?tab=system");
  await expect(page.locator('[data-zorec="slot-notifications"]')).toContainText("Run by OpsTend");
  await expect(page.locator('[data-zorec="slot-storage"]')).toContainText("Not possible yet");
  // The demo's ntfy server offers the slot, but no channel points at it; the entry is used.
  await expect(page.locator('[data-zorec="slot-app-push"]')).toContainText("not in use");
  await expect(page.locator('[data-zorec="slot-app-entry"]')).not.toContainText("not in use");
  await expect(page.locator('[data-zorec="slot-backups"]')).toContainText("No copy outside the fleet yet.");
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
      const data = await (await route.fetch()).json();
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
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps/kuma");
  await expect(page.getByText("By hand").first()).toBeVisible();
  // Each backup says how big its data is and how much of it took new room.
  await expect(card.getByText(/ of it stored for the first time/).first()).toBeVisible();
});

test("an application is installed into a sandbox with isolation preview", async ({ page }) => {
  await page.goto("/#/apps?tab=catalog");
  await page.locator(".app-card", { hasText: "Whoami" }).getByRole("link", { name: "Install" }).click();
  await expect(page.getByRole("heading", { name: "Install Whoami test service" })).toBeVisible();
  for (let i = 0; i < 4; i++) {
    // The hosts arrive with the preview and move the buttons down; a click while they
    // arrive can land beside "Next". Leave step 4 only once they are shown.
    if (i === 3) await expect(page.locator('input[name="host"]').first()).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "Next" }).click();
    // One step at a time: the next click only once the step it leads to is shown.
    await expect(page.locator('[aria-current="step"]')).toHaveText(new RegExp(`^${i + 2}\\. `));
  }
  await expect(page.getByText("No internet access.")).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".diagram-canvas svg")).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Start the sandbox" }).click();
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps?tab=sandboxes");
  await expect(page.getByRole("cell", { name: /Whoami test service \(Sandbox\)/ })).toBeVisible();
});

test("the security page says where its data comes from, scans when asked and shows what was fixed", async ({ page }) => {
  await page.goto("/#/security");
  const source = page.getByTestId("scan-source");
  await expect(source).toContainText("Vulnerability data:");
  await expect(source).toContainText(/with the data of the service at https:\/\/[\d.]+:8444 \(\d+ hours old\)/);
  await expect(source).not.toContainText("osv.dev");
  await expect(source.getByRole("link", { name: "Change the source" })).toHaveAttribute("href", "#/apps?tab=system");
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
  await expect(card).toContainText("Fedora, Arch Linux ARM");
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
