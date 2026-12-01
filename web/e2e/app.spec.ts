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

test.describe.configure({ mode: "serial" });

test("operations shows incidents and decisions, and a decision can be approved", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Betrieb" })).toBeVisible();
  await expect(page.getByText("Störungen")).toBeVisible();
  const decisions = page.locator("section", { has: page.getByRole("heading", { name: "Anstehende Entscheidungen" }) });
  const decision = decisions.locator(".item", { hasText: "Firmware 7.2.123 auf sw-werkstatt" });
  await expect(decision).toBeVisible();
  await decision.getByRole("button", { name: /Freigeben/ }).click();
  await expect(page.getByRole("dialog")).toContainText("Firmware auf sw-werkstatt installieren");
  await page.getByRole("button", { name: "Freigeben und ausführen" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
  await expect(page.locator(".pill", { hasText: "Erledigt" }).first()).toBeVisible({ timeout: 20_000 });
});

test("a guest can be snapshotted through a previewed job", async ({ page }) => {
  await page.goto("/#/infra?tab=guests");
  await page.getByRole("cell", { name: /^fotos/ }).click();
  await expect(page.getByRole("heading", { name: "fotos" })).toBeVisible();
  await page.getByRole("button", { name: "Snapshot" }).click();
  await page.getByRole("button", { name: "Vorschau erstellen" }).click();
  await expect(page.getByRole("dialog")).toContainText("Snapshot");
  await page.getByRole("button", { name: "Freigeben und ausführen" }).click();
  await expect(page.locator(".pill", { hasText: "Erledigt" }).first()).toBeVisible({ timeout: 20_000 });
});

test("the topology renders with excaliplant and elements are selectable", async ({ page }) => {
  await page.goto("/#/network/topology");
  const svg = page.locator(".topo svg");
  await expect(svg).toBeVisible({ timeout: 20_000 });
  await expect(svg).toContainText("sw-werkstatt");
  // excaliplant puts transparent hit areas over each element; click by position like a user.
  const box = await svg.locator("text", { hasText: "sw-werkstatt" }).first().boundingBox();
  if (!box) throw new Error("switch not drawn");
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  await expect(page.getByRole("link", { name: "Details öffnen" })).toBeVisible();
});

test("network insights join UniFi and Proxmox facts", async ({ page }) => {
  await page.goto("/#/network");
  await expect(page.getByText(/nutzt VLAN 40, aber sw-werkstatt Port 2 führt es nicht/)).toBeVisible();
  await expect(page.getByText(/läuft mit 100 statt 1000 Mbit\/s/)).toBeVisible();
});

test("path check explains why the guest network is blocked", async ({ page }) => {
  await page.goto("/#/network/path");
  await page.getByLabel("Von").selectOption({ label: "handy-tom (Client)" });
  await page.getByLabel("Nach").selectOption({ label: "medien (VM)" });
  await page.getByRole("button", { name: "Pfad prüfen" }).click();
  await expect(page.getByText("nicht erreichbar")).toBeVisible();
});

test("Zorec answers from live state without a language model", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Zorec fragen" }).click();
  await page.getByRole("button", { name: "Welche Updates gibt es?" }).click();
  await expect(page.locator(".msg").last()).toContainText("Updates verfügbar");
});

test("an application is drafted from a repository without AI", async ({ page }) => {
  await page.goto("/#/apps/new");
  await page.getByRole("button", { name: "Beispiel laden" }).click();
  await page.getByRole("button", { name: "Ohne KI: mit festen Regeln entwerfen" }).click();
  await expect(page.getByText("Entwurf: Wetterstation")).toBeVisible();
  await expect(page.getByText(/Gib das Geheimnis API_TOKEN/)).toBeVisible();
  await expect(page.getByRole("link", { name: "In einer Sandbox testen" })).toBeVisible();
});

test("a model builds an adapter, a person approves it", async ({ page }, info) => {
  const name = `Messstation ${info.project.name}`;
  await page.goto("/#/apps/new");
  await page.getByText("Füge die Installationsanleitung ein").click();
  await page.getByLabel("Installationsanleitung").fill("docker run -p 80:80 nginx:1.27-alpine");
  await page.getByLabel("Name der Software").fill(name);
  await page.getByRole("button", { name: "Adapter mit KI bauen" }).click();
  await page.getByRole("button", { name: "Freigeben und ausführen" }).click();
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await expect(page.getByText("Vor der Freigabe prüfen")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Versuch 2")).toBeVisible();
  await expect(page.getByText("docker.io/library/nginx:1.27-alpine").first()).toBeVisible();
  await page.getByRole("button", { name: "Adapter freigeben" }).click();
  await expect(page.getByText("Freigegebener Adapter")).toBeVisible();
  await expect(page.getByRole("link", { name: "Installieren" })).toBeVisible();
});

test("a second factor is set up with a code from an authenticator app", async ({ page }) => {
  await page.goto("/#/settings?tab=signin");
  await page.getByLabel("Dein Passwort").fill("demo has no password");
  await page.getByRole("button", { name: "Einrichten" }).click();
  await expect(page.getByRole("img", { name: /QR-Code/ })).toBeVisible();
  const key = await page.getByTestId("second-factor-key").innerText();
  await page.getByLabel("Code", { exact: true }).fill(totp(key));
  await page.getByRole("button", { name: "Aktivieren", exact: true }).click();
  await expect(page.getByTestId("recovery-codes")).toContainText("-");
  const recovery = (await page.getByTestId("recovery-codes").innerText()).split("\n")[0];
  await page.getByRole("button", { name: "Ich habe sie gesichert" }).click();
  await expect(page.getByText("Noch 10 Wiederherstellungscodes")).toBeVisible();
  await page.getByLabel("Dein Passwort").fill("demo has no password");
  await page.getByLabel("Code", { exact: true }).fill(recovery);
  await page.getByRole("button", { name: "Deaktivieren", exact: true }).click();
  await expect(page.getByRole("button", { name: "Einrichten" })).toBeVisible();
});

test("an account for another person is added and removed", async ({ page }) => {
  await page.goto("/#/settings?tab=users");
  await page.getByRole("button", { name: "Konto hinzufügen" }).first().click();
  await page.locator('input[name="new-user-name"]').fill("Vera");
  await page.locator('input[name="new-user-password"]').fill("a long enough password");
  await page.getByRole("dialog").getByRole("button", { name: "Speichern" }).click();
  const row = page.locator(".item", { hasText: "Vera" });
  await expect(row).toContainText("Betrachter");
  await row.getByRole("button", { name: "Entfernen" }).click();
  await expect(page.getByRole("dialog")).toContainText("gelten sofort nicht mehr");
  await page.getByRole("dialog").getByRole("button", { name: "Entfernen" }).click();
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
  await card.getByRole("button", { name: "Speichern" }).click();
  await expect(card).toContainText("Gespeichert");
  await page.reload();
  await expect(page.getByTestId("oidc-settings").locator('input[name="oidc-admins"]')).toHaveValue("ops-admins, it");
});

test("OpsTend's own backup is set up with a recovery code that is shown once", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("OpsTend selbst hat noch kein Backup")).toBeVisible();
  await page.getByRole("link", { name: "Einrichten", exact: true }).click();
  await page.getByRole("button", { name: "Wiederherstellungscode erzeugen" }).click();
  await page.getByRole("dialog").locator('[name="account-password"]').fill("the demo asks for none");
  await page.getByRole("dialog").getByRole("button", { name: "Erzeugen" }).click();
  await expect(page.getByTestId("copy-value").first()).toHaveText(/^([0-9A-HJKMNP-TV-Z]{4}-){13}[0-9A-HJKMNP-TV-Z]{4}$/);
  await page.getByRole("button", { name: "Ich habe den Code gesichert" }).click();
  await expect(page.getByRole("cell", { name: "Aktuell" }).first()).toBeVisible();
  await page.goto("/#/");
  await expect(page.getByRole("heading", { name: "Betrieb" })).toBeVisible();
  await expect(page.getByText("OpsTend selbst hat noch kein Backup")).toHaveCount(0);
});

test("the key for stored secrets is replaced, with what that does not do", async ({ page }) => {
  await page.goto("/#/settings?tab=recovery");
  const card = page.locator("section", { has: page.getByRole("heading", { name: "Schlüssel für gespeicherte Geheimnisse" }) });
  const before = await card.getByText(/Schlüssel: [0-9a-f]{8}/).innerText();
  await card.getByRole("button", { name: "Schlüssel ersetzen" }).click();
  await expect(page.getByRole("dialog")).toContainText("nicht wieder geheim");
  await page.locator('[name="key-password"]').fill("the demo asks for none");
  await page.getByRole("dialog").getByRole("button", { name: "Ersetzen", exact: true }).click();
  await expect(card).toContainText("Zuletzt ersetzt", { timeout: 20_000 });
  await expect(card.getByText(/Schlüssel: [0-9a-f]{8}/)).not.toHaveText(before);
});

test("storage outside the fleet is set up, with an honest warning until then", async ({ page }) => {
  await page.goto("/#/settings?tab=offsite");
  await expect(page.getByText("Backups liegen nur auf deinen eigenen Rechnern.")).toBeVisible();
  await page.getByRole("button", { name: "Speicher einrichten" }).click();
  await page.getByRole("button", { name: "SFTP" }).click();
  await expect(page.locator('[name="offsite-host_key"]')).toBeVisible();
  await page.locator('[name="offsite-host"]').fill("backup.example.com");
  await page.locator('[name="account-password"]').fill("the demo asks for none");
  await page.getByRole("button", { name: "Prüfen und speichern" }).click();
  await expect(page.getByText("Die Demo verbindet sich mit keinem Speicher.")).toBeVisible();
});

test("system services and applications are told apart", async ({ page }) => {
  await page.goto("/#/apps");
  await expect(page.locator("tr.role-system", { hasText: "ntfy" })).toContainText("Systemdienst");
  await expect(page.locator("tr.role-app", { hasText: "Uptime Kuma" })).toBeVisible();
  await page.goto("/#/apps?tab=system");
  await expect(page.locator('[data-zorec="slot-notifications"]')).toContainText("Von OpsTend betrieben");
  await expect(page.locator('[data-zorec="slot-storage"]')).toContainText("Noch nicht möglich");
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
  const problems: string[] = [];
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  page.on("console", (m) => m.type() === "error" && problems.push(`console: ${m.text()}`));
  test.info().attach("problems", { body: "", contentType: "text/plain" });
  page.on("close", () => undefined);
  await page.goto("/#/settings?tab=notifications");
  await page.waitForTimeout(1500);
  if (problems.length) console.log("PAGE PROBLEMS", JSON.stringify(problems));
  const button = page.getByRole("button", { name: "Zufälliges erzeugen" });
  if (!(await button.isVisible().catch(() => false))) {
    await page.waitForTimeout(8000);
    const main = await page.locator("main").innerText().catch((e) => `no main: ${e}`);
    const api = await page.evaluate(async () => {
      const out: Record<string, unknown> = {};
      for (const u of ["/api/session", "/api/notifications", "/api/users", "/api/push"]) {
        try { const r = await fetch(u); out[u] = `${r.status} ${(await r.text()).slice(0, 160)}`; } catch (e) { out[u] = String(e); }
      }
      return out;
    });
    console.log("PAGE STATE", JSON.stringify({ url: page.url(), main: main.slice(0, 1500), api, problems }));
  }
  await page.getByRole("button", { name: "Zufälliges erzeugen" }).click();
  await expect(page.locator('input[name="notifications-topic"]')).toHaveValue(/^opstend-[a-z0-9]{12}$/);
  await page.locator('input[name="notifications-enabled"]').check();
  await page.getByRole("button", { name: "Speichern und Test senden" }).click();
  await expect(page.getByText("Testnachricht gesendet")).toBeVisible();
});

test("which nodes may decide is chosen with what it means", async ({ page }) => {
  await page.goto("/#/cluster");
  const row = page.getByRole("row", { name: /nuc-c/ });
  await row.getByRole("button", { name: "Darf nuc-c Controller sein?" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("verliert seine Stimme");
  await dialog.getByRole("button", { name: "Übernehmen" }).click();
  await expect(row.getByRole("button", { name: "Darf nuc-c Controller sein?" })).toHaveText("Nein");
});

test("removing a node shows what it means before anything happens", async ({ page }) => {
  await page.goto("/#/cluster");
  await page.getByRole("row", { name: /nuc-c|edge-01|pve-01/ }).first().getByRole("button", { name: "Entfernen" }).click();
  await expect(page.getByRole("dialog")).toContainText("nicht mehr mit dem Cluster verbinden");
  await expect(page.getByRole("dialog")).toContainText("gestohlen");
  await page.getByRole("button", { name: "Abbrechen" }).click();
});

test("a setting of an installed application is changed as a job", async ({ page }) => {
  await page.goto("/#/apps/mqtt-broker");
  const button = page.getByRole("button", { name: "Änderungen übernehmen" });
  await expect(button).toBeDisabled();
  await page.locator('input[name="change-allow_anonymous"]').check();
  await button.click();
  await expect(page.getByRole("dialog")).toContainText("allow_anonymous");
  await expect(page.getByRole("dialog")).toContainText("Datenkopie");
  await page.getByRole("button", { name: "Abbrechen" }).click();
});

test("a newer application version is offered and installed as a job", async ({ page }) => {
  await page.goto("/#/updates");
  await expect(page.getByRole("link", { name: /MQTT Broker/ })).toContainText("neues Image");
  await page.getByRole("link", { name: /Uptime Kuma/ }).click();
  await expect(page.getByText("Neue Hauptversion")).toBeVisible();
  await page.getByRole("button", { name: "Aktualisieren" }).click();
  await expect(page.getByRole("dialog")).toContainText("Kopie");
  await page.getByRole("button", { name: "Abbrechen" }).click();
});

test("an application is backed up and shows that its backup restores", async ({ page }) => {
  await page.goto("/#/apps/kuma");
  const card = page.locator(".card", { has: page.getByRole("button", { name: "Jetzt sichern" }) }).first();
  await expect(card.getByText("Wiederherstellung getestet").first()).toBeVisible();
  await expect(card.getByText("jede Nacht").first()).toBeAttached();
  await page.getByRole("button", { name: "Jetzt sichern" }).click();
  await expect(page.getByRole("dialog")).toContainText("sichern");
  await page.getByRole("button", { name: "Freigeben und ausführen" }).click();
  await expect(page.locator(".pill", { hasText: "Erledigt" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps/kuma");
  await expect(page.getByText("Von Hand").first()).toBeVisible();
});

test("an application is installed into a sandbox with isolation preview", async ({ page }) => {
  await page.goto("/#/apps?tab=catalog");
  await page.locator(".app-card", { hasText: "Whoami" }).getByRole("link", { name: "Installieren" }).click();
  await expect(page.getByRole("heading", { name: "Whoami test service installieren" })).toBeVisible();
  for (let i = 0; i < 4; i++) await page.getByRole("button", { name: "Weiter" }).click();
  await expect(page.getByText("Kein Internetzugang.")).toBeVisible();
  await expect(page.locator(".diagram-canvas svg")).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Sandbox starten" }).click();
  await page.getByRole("button", { name: "Freigeben und ausführen" }).click();
  await expect(page.locator(".pill", { hasText: "Erledigt" }).first()).toBeVisible({ timeout: 20_000 });
  await page.goto("/#/apps?tab=sandboxes");
  await expect(page.getByRole("cell", { name: /Whoami test service \(Sandbox\)/ })).toBeVisible();
});

test("theme toggles to dark and the app stays readable", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Darstellung wechseln" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  expect(bg).not.toBe("rgb(243, 246, 245)");
});

test("updates are planned in waves that keep quorum", async ({ page }) => {
  await page.goto("/#/updates");
  await expect(page.getByRole("heading", { name: "Abgestimmter Rollout" })).toBeVisible();
  await expect(page.locator(".steps li").first()).toContainText("Vorhut");
});

test("Zorec opens pages and draws a network path in the side panel", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Zorec fragen" }).click();
  await page.locator("#zorec-q").fill("Öffne die Sicherheit");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#\/security/);
  await expect(page.getByText("Sicherheit geöffnet")).toBeVisible();
  await page.locator("#zorec-q").fill("Erreicht laptop-anna den drucker?");
  await page.keyboard.press("Enter");
  const canvas = page.getByRole("complementary", { name: "Diagramm" });
  await expect(canvas).toContainText("Weg von laptop-anna nach drucker");
  await expect(canvas.getByRole("img", { name: /Weg von laptop-anna/ })).toBeVisible();
});

test("AI settings show what a permission adds before saving", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  await expect(page.getByText("Zorec arbeitet mit Regeln")).toBeVisible();
  await expect(page.getByText("Funktioniert ohne KI")).toBeVisible();
  await page.locator(".cap", { hasText: "Selbst handeln" }).locator("input").check({ force: true });
  const diff = page.locator(".diff");
  await expect(diff).toContainText("+ Behebt Probleme nachts, ohne auf dich zu warten");
  await expect(page.getByText("Ungespeicherte Änderungen")).toBeVisible();
  await page.getByRole("button", { name: "Verwerfen" }).click();
  await expect(diff).toHaveCount(0);
  await expect(page.getByText("gemma4:e2b-it-q4_K_M")).toBeVisible();
});

test("full automation is one click and can be taken back", async ({ page }) => {
  await page.goto("/#/settings?tab=automation");
  await page.getByRole("button", { name: /Volle Automatisierung/ }).click();
  await expect(page.getByRole("button", { name: /Volle Automatisierung/ })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: /Ausgewogen/ }).click();
  await expect(page.getByRole("button", { name: /Ausgewogen/ })).toHaveAttribute("aria-pressed", "true");
});

test("a host console opens beside the host details, grows and keeps its session", async ({ page }) => {
  await page.goto("/#/hosts/linux%3Anuc-c");
  const panel = page.locator(".console-panel");
  await expect(panel).toHaveClass(/closed/);
  await page.getByRole("button", { name: "Konsole öffnen" }).click();
  await expect(panel).toHaveClass(/compact/);
  await expect(panel.getByText("Verbunden")).toBeVisible();
  const compact = await panel.boundingBox();
  const term = page.locator(".console-term");
  await term.click();
  await page.keyboard.type("uptime\r");
  await expect(term).toContainText("load average");
  await page.getByRole("button", { name: "Vergrößern" }).click();
  await expect(panel).toHaveClass(/expanded/);
  const big = await panel.boundingBox();
  expect(big!.width * big!.height).toBeGreaterThan(compact!.width * compact!.height * 2.5);
  await expect(term).toContainText("load average"); // same session after resizing
  await expect(page.locator(".console-panel .xterm-helper-textarea")).toBeFocused();
  await page.keyboard.type("@zorec warum ist sensorik ausgefallen?");
  await page.keyboard.press("Enter");
  await expect(term).toContainText("Zorec");
  await page.getByRole("button", { name: "Verkleinern" }).click();
  await expect(panel).toHaveClass(/compact/);
  await expect(term).toContainText("load average");
});

test("Zorec runs read-only diagnostics on its own and shows the output", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Zorec fragen" }).click();
  await page.locator("#zorec-q").fill("Warum ist Sensorik ausgefallen?");
  await page.keyboard.press("Enter");
  const cards = page.getByTestId("zorec-command");
  await expect(cards).toHaveCount(2);
  await expect(cards.first()).toContainText("podman ps -a --filter name=sensorik");
  await expect(cards.first()).toContainText("nur lesen");
  await expect(cards.last()).toContainText("ttyUSB0"); // ran automatically, output in the chat
});

test("command execution is set per mode in the AI settings", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  const row = page.locator(".exec-row", { hasText: "Im Chat" });
  await expect(row.getByRole("button", { name: "Nur Lesen selbstständig" })).toHaveAttribute("aria-pressed", "true");
  await row.getByRole("button", { name: "Alles selbstständig" }).click();
  await expect(row).toContainText("Alles, was nicht gesperrt ist, läuft sofort");
  await expect(page.getByText("Ungespeicherte Änderungen")).toBeVisible();
});

test("adding a host from a network search takes a few clicks", async ({ page }) => {
  await page.goto("/#/infra");
  await page.getByRole("link", { name: "Host hinzufügen" }).click();
  await page.getByRole("button", { name: /In meinem Netz/ }).click();
  const found = page.getByTestId("candidates");
  await expect(found).toContainText("raspi-keller");
  await expect(found.locator(".candidate", { hasText: "nuc-c" })).toBeDisabled();
  await found.locator(".candidate", { hasText: "minipc" }).click();
  await expect(page.getByTestId("fingerprint")).toContainText("SHA256:");
  await page.getByRole("button", { name: "Ja, das ist mein Host" }).click();
  await page.locator('input[name="ssh-password"]').fill("one-time-password");
  await page.getByRole("button", { name: "Host hinzufügen" }).click();
  await expect(page.getByTestId("task-steps")).toContainText("Per SSH verbinden");
  await page.getByRole("button", { name: "Host öffnen" }).click({ timeout: 20_000 });
  await expect(page.getByRole("heading", { name: "minipc" })).toBeVisible();
});

test("an external host brings up a VPN, which can then be moved", async ({ page }) => {
  await page.goto("/#/infra/add");
  await page.getByRole("button", { name: /Externer Host/ }).click();
  await page.locator('input[name="external-address"]').fill("10.20.10.57");
  await page.getByRole("button", { name: "Weiter" }).click();
  await page.getByRole("button", { name: "Ja, das ist mein Host" }).click();
  await expect(page.getByTestId("vpn-plan")).toContainText("WireGuard");
  await page.locator('input[name="ssh-password"]').fill("one-time-password");
  await page.getByRole("button", { name: "Host hinzufügen" }).click();
  await expect(page.getByTestId("task-steps")).toContainText("Tunnel funktioniert", { timeout: 20_000 }); // translated on read;
  await page.getByRole("link", { name: "VPN anzeigen" }).click({ timeout: 20_000 });
  await expect(page.getByRole("row", { name: /raspi-keller/ })).toContainText("verbunden");
  await expect(page.getByRole("combobox", { name: "Was raspi-keller erreichen darf" })).toHaveValue("cluster");
  await page.getByRole("combobox", { name: "Was raspi-keller erreichen darf" }).selectOption("network");
  await expect(page.getByRole("dialog")).toContainText("dein ganzes Netz erreichen lassen");
  await page.getByRole("button", { name: "Abbrechen" }).click();
  await page.getByRole("button", { name: "Umziehen", exact: true }).click();
  await page.getByTestId("vpn-targets").getByRole("button", { name: "Hierhin umziehen" }).first().click();
  await expect(page.getByRole("dialog")).toContainText("VPN-Dienst nach");
});

test("two new Proxmox nodes are joined into an HA cluster", async ({ page }) => {
  for (const address of ["10.20.10.31", "10.20.10.32"]) {
    await page.goto("/#/infra");
    await page.getByRole("link", { name: "Host hinzufügen" }).click();
    await page.getByRole("button", { name: /In meinem Netz/ }).click();
    // Wait for the search to finish, as a person would: results appear above the form
    // below and move it. A button that moves while it is pressed gets no click (Firefox).
    await expect(page.getByTestId("candidates")).toContainText("nuc-c");
    await expect(page.getByRole("button", { name: "Erneut suchen" })).toBeEnabled();
    await page.getByText("Der Host steht nicht in der Liste").click();
    await page.locator('input[name="manual-address"]').fill(address);
    await page.locator("select").last().selectOption("proxmox");
    await page.getByRole("button", { name: "Weiter" }).click();
    await page.getByRole("button", { name: "Ja, das ist mein Host" }).click();
    await page.locator('input[name="pve-password"]').fill("root-password-1");
    await page.getByRole("button", { name: "Host hinzufügen" }).click();
    await expect(page.getByRole("button", { name: "Host öffnen" })).toBeVisible({ timeout: 20_000 });
  }
  await page.goto("/#/infra/clusters");
  await expect(page.getByText("Cluster home")).toBeVisible();
  await page.getByRole("button", { name: "Zu einem HA-Cluster zusammenschließen" }).click();
  for (const field of await page.locator('input[type="password"]').all()) await field.fill("root-password-1");
  await page.getByRole("button", { name: "Prüfen", exact: true }).click();
  await expect(page.getByTestId("preflight")).toContainText("Hochverfügbarkeit braucht 3 Stimmen");
  await page.getByRole("button", { name: "Cluster anlegen" }).click();
  await expect(page.getByTestId("task-steps")).toContainText("hinter einer Verbindung", { timeout: 20_000 });
});

test("a guest shows whether it can fail over and turns HA on as a job", async ({ page }) => {
  await page.goto("/#/guests/pve%3Ahome%3A101");
  await expect(page.getByTestId("ha-card")).toContainText("gemeinsamem Speicher");
  await page.getByRole("button", { name: "Aktivieren" }).click();
  await expect(page.getByRole("dialog")).toContainText("hochverfügbar machen");
});

test("a running application moves to another host with a fixed address", async ({ page }) => {
  await page.goto("/#/apps/mqtt-broker");
  await page.getByRole("button", { name: "Auf anderen Host umziehen" }).click();
  const dialog = page.getByTestId("move-dialog");
  await expect(dialog).toContainText("Feste Adresse");
  await dialog.locator('input[name="move-host"]:not([disabled])').first().check();
  await dialog.locator('input[name="fixed-address"]').fill("10.20.10.60/24");
  await page.getByRole("button", { name: "Vorschau erstellen" }).click();
  await expect(page.getByRole("dialog")).toContainText("auf");
  await expect(page.getByRole("dialog")).toContainText("kurze Unterbrechung");
  await page.getByRole("button", { name: "Freigeben und ausführen" }).click();
  await expect(page).toHaveURL(/#\/jobs\//);
});

test("Zorec's face follows what happens", async ({ page }) => {
  await page.goto("/#/");
  const corner = page.getByRole("button", { name: "Zorec fragen" });
  // The demo has open problems: the corner button says so with its face.
  await expect(corner).toHaveAttribute("data-mood", /^(critical|warning|offline)$/);
  await expect(corner.locator("svg.zorec-mascot")).toHaveAttribute("data-mood", /critical|warning|offline/);
  await corner.click();
  const face = page.getByTestId("zorec-gesture");
  await expect(face).toHaveAttribute("data-gesture", /listening|setup/);
  await page.locator("#zorec-q").fill("Wie wird das Wetter morgen?");
  await page.keyboard.press("Enter");
  await expect(face).toHaveAttribute("data-gesture", "missing-data");
  await page.locator("#zorec-q").fill("W");
  await expect(face).toHaveAttribute("data-gesture", "listening");
});

test("every face of Zorec is shown side by side with its meaning", async ({ page }) => {
  await page.goto("/#/settings?tab=ai");
  const gallery = page.getByTestId("gesture-gallery");
  await gallery.getByText(/Alle 28 anzeigen/).click();
  await expect(gallery.locator("[data-gesture-name]")).toHaveCount(18);
  await expect(gallery.locator("[data-mood-name]")).toHaveCount(10);
  await expect(gallery).toContainText("döst er ein");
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
    await expect(page.getByText("pi-2 (10.0.0.9) ist bereit")).toBeVisible();
    await expect(page).not.toHaveURL(/code=/);
    await page.getByRole("button", { name: /Mit meinem bestehenden OpsTend verbinden/ }).click();
    await expect(page.locator('input[name="setup-code"]')).toHaveCount(0);
    await page.locator('textarea[name="connection-code"]').fill("opstend1.abc.def.ghi");
    await page.getByRole("button", { name: "Verbinden", exact: true }).click();
    await expect(page.getByText("Anmelden", { exact: false }).first()).toBeVisible({ timeout: 15_000 });
    expect(sent).toEqual([{ code: "ABCD-EFGH-JKMN", connection_code: "opstend1.abc.def.ghi", name: "" }]);
  });
});

test("the cluster page hands out a connection code and the search finds a waiting OpsTend", async ({ page }) => {
  await page.goto("/#/cluster");
  await page.getByRole("button", { name: "Knoten verbinden" }).click();
  await expect(page.getByTestId("connect-node")).toContainText("Mit meinem bestehenden OpsTend verbinden");
  await expect(page.getByTestId("connect-node").getByTestId("copy-value").first()).toContainText("opstend1.");
  await page.goto("/#/infra/add");
  await page.getByRole("button", { name: /In meinem Netz/ }).click();
  await page.getByTestId("candidates").locator(".candidate", { hasText: "kammer" }).click();
  await page.getByRole("button", { name: "Ja, das ist mein Host" }).click();
  await page.locator('input[name="setup-code"]').fill("ABCD-EFGH-JKMN");
  await page.getByRole("button", { name: "Verbinden", exact: true }).click();
  await expect(page.getByTestId("task-steps")).toContainText("kammer ist gesund", { timeout: 20_000 });
});

test("API tokens are shown once and can be revoked", async ({ page }) => {
  await page.goto("/#/settings?tab=api");
  await page.locator('input[name="token-name"]').fill("backup-script");
  await page.getByRole("button", { name: "Token erstellen" }).click();
  await expect(page.getByTestId("new-token").getByTestId("copy-value")).toContainText("ot_");
  await page.getByRole("button", { name: "Ich habe es gespeichert" }).click();
  const row = page.locator(".item", { hasText: "backup-script" });
  await expect(row).toContainText("Bedienen");
  await row.getByRole("button", { name: "Widerrufen" }).click();
  await expect(row).toHaveCount(0);
});

test("an AI program gets its own access, which cannot be an administrator", async ({ page }) => {
  await page.goto("/#/settings?tab=api");
  const rights = page.locator('select[name="token-role"]');
  await rights.selectOption("admin");
  await page.locator('select[name="token-kind"]').selectOption("ai");
  await expect(rights.locator("option")).toHaveText(["Nur lesen", "Lesen und Änderungen vorbereiten (du gibst sie frei)"]);
  await page.locator('input[name="token-name"]').fill("assistant");
  await page.getByRole("button", { name: "Token erstellen" }).click();
  const shown = page.getByTestId("new-token");
  await expect(shown.getByTestId("copy-value").first()).toContainText("ot_");
  await expect(shown).toContainText("claude mcp add --transport http opstend");
  await expect(shown).toContainText("/mcp");
  await page.getByRole("button", { name: "Ich habe es gespeichert" }).click();
  const row = page.locator(".item", { hasText: "assistant" });
  await expect(row).toContainText("KI-Zugang");
  await row.getByRole("button", { name: "Widerrufen" }).click();
  await expect(row).toHaveCount(0);
});

test("an external host can use your own VPN instead", async ({ page }) => {
  await page.goto("/#/infra/add");
  await page.getByRole("button", { name: /Externer Host/ }).click();
  await page.locator('input[name="external-address"]').fill("100.92.14.7");
  await page.getByRole("button", { name: "Weiter" }).click();
  await page.getByRole("button", { name: "Ja, das ist mein Host" }).click();
  await page.locator('input[value="wireguard"]').check();
  const add = page.getByRole("button", { name: "Host hinzufügen" });
  await page.locator('input[name="ssh-password"]').fill("one-time-password");
  await page.locator('textarea[name="wireguard-config"]').fill("[Interface]\nPrivateKey = " + "A".repeat(43) + "=\nAddress = 10.8.0.2/24\nPostUp = id\n[Peer]\nPublicKey = " + "B".repeat(42) + "A=\nAllowedIPs = 0.0.0.0/0\n");
  await add.click();
  await expect(page.locator(".banner.warn")).toContainText("PostUp");
  await page.locator('input[value="connected"]').check();
  await add.click();
  await expect(page.getByTestId("task-steps")).toContainText("Beide Richtungen funktionieren", { timeout: 20_000 });
});

test("local network access for an application is an explicit choice", async ({ page }) => {
  await page.goto("/#/apps/kuma");
  await expect(page.getByText("Darf Geräte in deinem lokalen Netz erreichen.", { exact: false })).toBeVisible();
  await page.goto("/#/apps/mqtt-broker");
  await expect(page.getByText("Erreicht weder diesen Host noch dein lokales Netz", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Ändern", exact: true }).click();
  await expect(page.locator('input[name="lan-access"]')).toHaveCount(0);
  await page.getByRole("dialog").getByText("Das ganze Internet").click();
  await expect(page.locator('input[name="lan-access"]')).not.toBeChecked();
});
