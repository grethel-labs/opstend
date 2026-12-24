import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { approveChange } from "./pages";

// These tests change the demo. They run in order on a separate server from app.spec.ts.
// The app keeps asking the API; a route handler still waiting for route.fetch() when a test
// ends would fail with "Test ended" on the next test of the worker. The routes go first.
test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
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
  await page.locator('[data-el="ai/permissions/run"]').getByRole("checkbox").check({ force: true });
  const diff = page.locator(".diff");
  await expect(diff).toContainText("+ Fixes problems at night without waiting for you");
  await expect(page.getByRole("region", { name: "Unsaved changes" })).toBeVisible();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(diff).toHaveCount(0);
  await expect(page.getByText("gemma4:e2b-it-q4_K_M")).toBeVisible();
});

test("the model search reaches beyond your network only with the permission to send data out", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  const reach = page.getByRole("group", { name: "Models from" });
  const external = page.locator('[data-el="ai/permissions/external"]').getByRole("checkbox");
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

/** Puts the page's changes forward as one job and approves its preview. */
async function saveRules(page: Page, says?: RegExp) {
  await page.getByRole("region", { name: "Unsaved changes" }).getByRole("button", { name: "Save", exact: true }).click();
  await approveChange(page, says);
}

test("full automation is one click and can be taken back", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  await page.getByRole("button", { name: /Full automation/ }).click();
  await approveChange(page, /Do it/);
  await expect(page.getByRole("button", { name: /Full automation/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: /Balanced/ }).click();
  await approveChange(page, /Propose/);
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
  await saveRules(page, /Off → Critical/);
  await epss.selectOption("0.1");
  await saveRules(page);
  await expect(epss.locator("option:checked")).toHaveText("10% chance of being exploited soon");
  await expect(card).toContainText("A reboot that a security update needs is proposed for the maintenance window.");

  await modes.getByRole("radio", { name: /All in the window/ }).check();
  await saveRules(page);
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
  await saveRules(page);
  await expect(risk).toHaveCount(0);
  await expect(card).toContainText("unless it would leave too few controllers to decide");
  await page.reload();
  await expect(page.getByTestId("security-updates").getByRole("radio", { name: /Install at once/ })).toBeChecked();

  // Back to the default, for the tests that follow.
  await page.getByTestId("security-updates").getByRole("radio", { name: /Known exploited at once/ }).check();
  await saveRules(page);
  await page.getByTestId("security-updates").locator('select[name="security-min-severity"]').selectOption("");
  await saveRules(page);
  await page.getByTestId("security-updates").locator('select[name="security-min-epss"]').selectOption("");
  await saveRules(page);
  await expect.poll(async () => (await (await page.request.get("/api/policy")).json()).security_updates)
    .toEqual({ timing: "exploited_at_once", min_severity: null, min_epss: null });
});

test("changes made one after the other go in one job, and both hold", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  const card = page.getByTestId("security-updates");
  const severity = card.locator('select[name="security-min-severity"]');
  const epss = card.locator('select[name="security-min-epss"]');
  const sent: unknown[] = [];
  page.on("request", (r) => { if (r.method() === "POST" && r.url().endsWith("/api/settings/changes")) sent.push(r.postDataJSON().changes); });
  const rules = async () => (await (await page.request.get("/api/policy")).json()).security_updates;
  await severity.selectOption("critical");
  await epss.selectOption("0.1");
  await saveRules(page, /Critical/);
  expect(sent).toEqual([{ "automation/security/severity": "critical", "automation/security/likelihood": 0.1 }]);
  await expect.poll(rules).toEqual({ timing: "exploited_at_once", min_severity: "critical", min_epss: 0.1 });

  // Back to the default, for the tests that follow.
  await severity.selectOption("");
  await epss.selectOption("");
  await saveRules(page);
  await expect.poll(rules).toEqual({ timing: "exploited_at_once", min_severity: null, min_epss: null });
});

test("a Proxmox server that OpsTend runs on is one machine, with its VMs and containers together", async ({ page }) => {
  await page.goto("/#/infra");
  const rows = page.locator(".host-row", { has: page.getByRole("link", { name: "nuc-a", exact: true }) });
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Proxmox VE 9.3.1");
  await expect(page.getByRole("link", { name: "Proxmox clusters" })).toBeVisible();
  // The old link by the Proxmox node's id leads to the same machine.
  await page.goto("/#/hosts/pve%3Ahome%3Anode%3Anuc-a");
  await expect(page.getByTestId("host-kind")).toContainText("Proxmox VE 9.3.1");
  await expect(page).toHaveURL(/hosts\/linux%3Anuc-a/);
  await expect(page.getByText("Proxmox cluster")).toBeVisible();
  await expect(page.locator("tbody tr", { hasText: "Proxmox" }).first()).toBeVisible();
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
  const row = page.locator('[data-el="ai/commands/chat"]');
  await expect(row.getByRole("button", { name: "Read-only on its own" })).toHaveAttribute("aria-pressed", "true");
  await row.getByRole("button", { name: "Everything on its own" }).click();
  await expect(row).toContainText("Everything that is not blocked runs at once");
  await expect(page.getByRole("region", { name: "Unsaved changes" })).toBeVisible();
});

test("adding a host from a network search takes a few clicks", async ({ page }) => {
  await page.goto("/#/infra");
  await page.getByRole("link", { name: "Add host" }).click();
  await page.getByRole("button", { name: /In my network/ }).click();
  const found = page.getByTestId("candidates");
  await expect(found).toContainText("raspi-cellar");
  await expect(found.locator("li", { hasText: "nuc-c" }).getByRole("button")).toHaveCount(0);
  await found.locator("li", { hasText: "minipc" }).getByRole("button").click();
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
  await page.getByRole("row", { name: /raspi-cellar/ }).getByRole("button", { name: "Prepare" }).click();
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
  await page.getByTestId("app-actions").getByText("More", { exact: true }).click();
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
  await expect(corner.locator(".zorec-figure")).toHaveAttribute("data-pose", /^(problem|offline)$/);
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
  await page.getByTestId("candidates").locator("li", { hasText: "storeroom" }).getByRole("button").click();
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
  expect(await page.evaluate(() => JSON.stringify((window as any).page.index()))).not.toContain("ot_");
  await page.getByRole("button", { name: "I saved it" }).click();
  const row = page.locator('[data-el^="api/tokens/"].line', { hasText: "backup-script" });
  await expect(row).toContainText("Operate");
  await row.getByRole("button", { name: "Revoke" }).click();
  await expect(row).toHaveCount(0);
});

test("a token for a start page reads the list of web applications and says so", async ({ page }) => {
  await page.goto("/#/settings?tab=api");
  await page.locator('input[name="token-name"]').fill("start-page");
  await page.locator('select[name="token-role"]').selectOption("viewer");
  await page.locator('input[name="token-only"]').check();
  await page.getByRole("button", { name: "Create token" }).click();
  const token = (await page.getByTestId("new-token").getByTestId("copy-value").innerText()).trim();
  await page.getByRole("button", { name: "I saved it" }).click();
  const bearer = { authorization: `Bearer ${token}` };
  expect((await page.request.get("/api/web-apps", { headers: bearer })).status()).toBe(200);
  expect((await page.request.get("/api/hosts", { headers: bearer })).status()).toBe(403);
  const row = page.locator('[data-el^="api/tokens/"].line', { hasText: "start-page" });
  await expect(row).toContainText("Only the list of web applications");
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
  const row = page.locator('[data-el^="api/tokens/"].line', { hasText: "assistant" });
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
  const row = page.locator('[data-el^="api/tokens/"].line', { hasText: "hermes" });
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
  const row = page.locator('[data-el^="api/tokens/"].line', { hasText: "paperclip" });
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

test("who may open a published name changes through a job that shows before and after", async ({ page }) => {
  await page.goto("/#/settings?tab=entry");
  const limited = page.getByTestId("entry-push.workshop.example");
  await limited.getByRole("button", { name: "Access" }).click();
  const form = limited.getByTestId("change-access");
  const shown = form.getByTestId("access-before-after");
  await expect(shown).toContainText("Before: only ");
  await expect(shown).toContainText("After: only ");
  await form.getByText("Everyone who knows the name").click();
  await expect(shown).toContainText("After: everyone");
  await form.getByRole("button", { name: "Prepare" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Change who may open push.workshop.example: before only ");
  await expect(dialog).toContainText(", after everyone");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(limited).toContainText("only for");
});

test("a path of a published name is blocked through a job that shows before and after", async ({ page }) => {
  await page.goto("/#/settings?tab=entry");
  const entry = page.getByTestId("entry-status.workshop.example");
  await entry.getByRole("button", { name: "Paths" }).click();
  const form = entry.getByTestId("change-paths");
  await form.getByRole("button", { name: "Add a path" }).click();
  await form.getByLabel("Path", { exact: true }).fill("/manage");
  // Without a sign-in service nobody could be asked to sign in there.
  await expect(form.getByLabel("What happens at /manage").locator("option")).toHaveText(["Blocked", "Open"]);
  await form.getByRole("button", { name: "Prepare" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Change the paths of status.workshop.example: before no rule for a path; after /manage blocked");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(entry).not.toContainText("blocked:");
});

test.describe("closed paths of an adapter", () => {
  // The service worker would answer some requests itself, past the answers set up here.
  test.use({ serviceWorkers: "block" });

  test("publishing a port whose adapter names an administration page blocks it unless chosen", async ({ page }) => {
    // The demo runs no such application: the list of targets says what one with it would.
    await page.route("**/api/publications/targets", async (route) => {
      const response = await route.fetch();
      const targets = await response.json();
      targets.workloads.find((w: { id: string }) => w.id === "kuma").ports[0].closed_paths = [{ path: "/admin", label: "Admin page" }];
      await route.fulfill({ response, json: targets });
    });
    let sent: Record<string, unknown> | null = null;
    await page.route("**/api/publications", async (route) => {
      if (route.request().method() === "POST") sent = route.request().postDataJSON();
      await route.continue();
    });
    await page.goto("/#/settings?tab=entry");
    await page.getByTestId("publish").click();
    const form = page.getByTestId("publish-form");
    await form.locator('select[name="publish-target"]').selectOption("kuma");
    await form.locator('input[name="publish-hostname"]').fill("kuma.workshop.example");
    await expect(form).toContainText("/admin · Admin page");
    await expect(form.getByLabel("What happens at /admin")).toHaveValue("blocked");
    await form.getByRole("button", { name: "Prepare" }).click();
    await expect(page.getByRole("dialog")).toContainText("Paths: /admin blocked");
    expect(sent).toMatchObject({ paths: [{ path: "/admin", mode: "blocked" }] });
  });
});

test("the certificate of a target that speaks HTTPS is checked, unless somebody chooses otherwise", async ({ page }) => {
  await page.goto("/#/settings?tab=entry");
  await page.getByTestId("publish").click();
  const form = page.getByTestId("publish-form");
  await form.locator('select[name="publish-kind"]').selectOption("guest");
  await form.locator('select[name="publish-target"]').selectOption("pve:home:101");
  await form.locator('input[name="publish-target-port"]').fill("8920");
  await form.locator('input[name="publish-hostname"]').fill("secure.workshop.example");
  await expect(form.getByRole("radiogroup", { name: "Certificate of the target" })).toHaveCount(0);
  await form.locator('input[name="publish-https"]').check();
  await expect(form.getByLabel("Check it: OpsTend reads it now")).toBeChecked();
  await form.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("Certificate of the target: checked with the public authorities");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });

  await page.goto("/#/settings?tab=entry");
  const entry = page.getByTestId("entry-secure.workshop.example");
  await expect(entry.getByTestId("target-check")).toContainText("for the name target.example.org");
  await entry.getByRole("button", { name: "Target" }).click();
  await entry.getByLabel("Do not check it").check();
  await entry.getByRole("button", { name: "Prepare" }).click();
  await expect(page.getByRole("dialog")).toContainText("after not checked");
  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.locator(".pill", { hasText: "Done" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/settings?tab=entry");
  await expect(entry.getByTestId("target-check")).toContainText("somebody chose that");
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
  // Whether it is installed depends on the tests before this one: the way in is the address.
  await page.goto("/#/apps/install/inference");
  await expect(page.getByTestId("variant-step")).toBeVisible();
  await expect(page.getByTestId("variant-step").locator("label.choice").filter({ hasText: "GPU" }).first()).toBeVisible();
});

test.describe(() => {
  // The service worker could fetch the job from the demo past the recorded response.
  test.use({ serviceWorkers: "block" });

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
});

// Changes the look schedule of the demo, so it runs here with the tests that change it.
test("an administrator sets how often OpsTend looks, and the status line follows", async ({ page }) => {
  await page.goto("/#/apps/sources");
  const box = page.getByTestId("look-schedule");
  await expect(box).toBeVisible();
  const hours = box.getByRole("spinbutton");
  await hours.fill("12");
  await box.getByRole("button", { name: "Save" }).click();
  await approveChange(page);
  await expect(box.getByText("Saved.")).toBeVisible();
  await expect.poll(async () => (await page.request.get("/api/catalog/look")).json()).toEqual({ interval_hours: 12 });
  await hours.fill("30");
  await expect(box.getByRole("button", { name: "Save" })).toHaveCount(0); // nothing that could be saved
  await box.getByLabel("Only when I ask").check();
  await box.getByRole("button", { name: "Save" }).click();
  await approveChange(page);
  await expect.poll(async () => (await page.request.get("/api/catalog/look")).json()).toEqual({ interval_hours: null });
  await page.goto("/#/apps");
  await expect(page.getByTestId("shop-status")).toContainText("Checks run when you ask");
  // Put it back for the tests that follow.
  await page.goto("/#/apps/sources");
  await box.getByLabel("Only when I ask").uncheck();
  await hours.fill("6");
  await box.getByRole("button", { name: "Save" }).click();
  await approveChange(page);
  await expect(box.getByText("Saved.")).toBeVisible();
});

test("an install with a variant step ends in its start button, not in one more Next", async ({ page }) => {
  await page.goto("/#/apps/install/inference");
  const next = page.getByRole("button", { name: "Next" });
  await next.click();
  await page.locator('input[name="setting-names"]').fill("10.0.0.1");
  await next.click();
  await next.click();
  await expect(page.locator('[aria-current="step"]')).toHaveText("Step 4 of 4: Check");
  await expect(page.getByRole("button", { name: /^(Start the sandbox|Install)$/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Next" })).toHaveCount(0);
});

// Every way into the install ends in its start button: the sandbox first, or straight into operation.
// Nothing is started; each test only walks to the last step.
for (const [name, path] of [
  ["a program with one variant", "/#/apps/install/whoami"],
  ["a program with several variants, the variant step first", "/#/apps/install/inference"],
  ["a program page's link with the variant chosen", "/#/apps/install/inference?variant=inference-gateway"],
  ["an old address naming one adapter of a program", "/#/apps/install/inference-gateway"],
] as const) {
  test(`the install of ${name} ends in its start button, in a sandbox and for operation`, async ({ page }) => {
    await page.goto(path);
    const next = page.getByRole("button", { name: "Next" });
    await expect(next).toBeVisible();
    for (let i = 0; i < 5 && (await next.count()) > 0; i++) {
      await expect(page.getByRole("heading", { level: 1 })).toContainText("Install");
      const names = page.locator('input[name="setting-names"]');
      if ((await names.count()) > 0 && !(await names.inputValue())) await names.fill("10.0.0.1");
      await next.click();
      await page.waitForTimeout(300);
    }
    await expect(page.locator('[aria-current="step"]')).toHaveText(/^Step (\d) of \1: Check$/);
    await expect(page.getByRole("button", { name: "Start the sandbox" })).toBeVisible();
    await expect(next).toHaveCount(0);
    await page.getByRole("button", { name: "Back" }).click();
    await page.getByRole("radio", { name: /Install for operation/ }).check();
    await page.getByRole("button", { name: "Next" }).click();
    await expect(page.getByRole("button", { name: "Install", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Next" })).toHaveCount(0);
  });
}
