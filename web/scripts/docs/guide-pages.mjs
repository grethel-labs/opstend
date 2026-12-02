// The annotated user guide: which views it shows and what each number explains.
//
// Elements are found by the app's own texts (translated through the catalog) and
// stable attributes. The browser test e2e/guide.spec.ts opens every view, so a
// renamed or removed element fails CI instead of leaving an outdated guide.

import { services } from "./guide-services.mjs";

const button = (name) => (page, t) => page.getByRole("button", { name: t(name), exact: true });
const text = (value) => (page, t) => page.getByText(t(value), { exact: true });
const css = (selector) => (page) => page.locator(selector);
const field = (name) => (page) => page.locator(`[name="${name}"]`);

const FRESH = { user: null, setup: true, joining: false, needs_code: true, node: { name: "wohnzimmer", address: "192.168.1.20" }, demo: false, version: "1.0.0" };

async function freshNode(page, lang) {
  await page.route("**/api/session", (route) => route.fulfill({ json: { ...FRESH, lang } }));
}

async function addExternalHost(page, t) {
  await page.getByRole("button", { name: new RegExp(t("External host")) }).click();
  await page.locator('input[name="external-address"]').fill("10.20.10.57");
  await button("Next")(page, t).click();
  await button("Yes, this is my host")(page, t).click();
  await page.locator('input[name="ssh-password"]').fill("one-time-password");
  await button("Add the host")(page, t).click();
  await page.getByRole("link", { name: t("Show the VPN") }).click({ timeout: 30_000 });
}

export const areas = {
  start: { de: "Einrichten und verbinden", en: "Set up and connect" },
  services: services.title,
  daily: { de: "Täglicher Betrieb", en: "Daily operation" },
  network: { de: "Netzwerk und Cluster", en: "Network and clusters" },
  settings: { de: "Zorec, Einstellungen und API", en: "Zorec, settings and API" },
};

/** Longer text before and after an area's pictures. */
const install = {
  de: `## Installieren

Du brauchst einen Linux-Rechner (Debian, Ubuntu, AlmaLinux und andere RHEL-Verwandte, Fedora, openSUSE, Alpine oder Arch; ab 1,5 GB Arbeitsspeicher und dazu, was deine Anwendungen brauchen), mit Internet und einem Konto, das \`sudo\` darf. Auf ihm gibst du ein:

\`\`\`sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
\`\`\`

Der Installer prüft die Prüfsumme der Version, installiert alles nach \`/opt/opstend\` und startet OpsTend. Zum Schluss gibt er drei Dinge aus:

- den **Link zur Einrichtung**, zum Beispiel \`https://192.168.1.20:8443/#/setup?code=…\`,
- den **Einrichtungscode** (später wieder mit \`sudo opstend setup-code\`),
- den **Fingerabdruck des Zertifikats** (SHA-256).

Öffne den Link in einem Browser im selben Netz; Port 8443 muss erreichbar sein. Der Browser warnt beim ersten Mal, weil OpsTend sein Zertifikat selbst ausstellt. Vergleiche in der Zertifikatsanzeige des Browsers den SHA-256-Fingerabdruck mit dem ausgegebenen; stimmt er, fahre fort. Mehr Optionen (Version, Beitritt per Code, Einrichtung aus einer Datei) stehen unter [Betrieb](../../operations.md#install).`,
  en: `## Install

You need a Linux machine (Debian, Ubuntu, AlmaLinux and other RHEL relatives, Fedora, openSUSE, Alpine or Arch; 1.5 GB of memory or more, plus what your applications need) with internet access and an account that may use \`sudo\`. On it, run:

\`\`\`sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
\`\`\`

The installer verifies the release's checksum, installs everything into \`/opt/opstend\` and starts OpsTend. At the end it prints three things:

- the **setup link**, for example \`https://192.168.1.20:8443/#/setup?code=…\`,
- the **setup code** (again later with \`sudo opstend setup-code\`),
- the **certificate fingerprint** (SHA-256).

Open the link in a browser on the same network; port 8443 has to be reachable. The first time, the browser warns because OpsTend issues its certificate itself. Compare the SHA-256 fingerprint in the browser's certificate viewer with the one printed; if they match, go on. More options (a version, joining with a code, setting up from a file) are under [Operations](../../operations.md#install).`,
};

export const framing = {
  start: { lead: install, tail: { de: "", en: "" } },
  services: { lead: services.lead, tail: services.tail },
};

export const views = [
  ...services.views.map((view) => ({ ...view, area: "services" })),
  {
    id: "first-start", area: "start", url: "/#/setup?code=ABCD-EFGH-JKMN", before: freshNode,
    title: { de: "Erster Aufruf", en: "First start" },
    intro: {
      de: "Nach der Installation öffnest du den Link, den der Installer ausgibt. Der Einrichtungscode steckt darin; ohne ihn kann niemand das Gerät übernehmen.",
      en: "After the installation, open the link the installer prints. It carries the setup code; without it nobody can take over the machine.",
    },
    marks: [
      { find: css('[data-zorec="setup-new"]'), de: "**Ein neues OpsTend:** das erste Gerät. Du legst dein Konto an.", en: "**A new OpsTend:** the first machine. You create your account." },
      { find: css('[data-zorec="setup-join"]'), de: "**Verbinden:** Das Gerät wird ein weiterer Knoten deines bestehenden OpsTend.", en: "**Connect:** the machine becomes another node of your existing OpsTend." },
    ],
  },
  {
    id: "join", area: "start", url: "/#/setup?code=ABCD-EFGH-JKMN", before: freshNode,
    steps: async (page) => page.locator('[data-zorec="setup-join"]').click(),
    title: { de: "Mit bestehendem OpsTend verbinden", en: "Connect to an existing OpsTend" },
    intro: { de: "Du brauchst nur einen Verbindungscode.", en: "All you need is one connection code." },
    marks: [
      { find: css(".setup-how"), de: "So bekommst du den Code in deinem bestehenden OpsTend.", en: "Where to get the code in your existing OpsTend." },
      { find: field("connection-code"), de: "Code einfügen. Er gilt einmal und 30 Minuten lang.", en: "Paste the code. It works once, for 30 minutes." },
      { find: button("Connect"), de: "Der Knoten tritt bei und startet neu. Danach meldest du dich mit deinem bisherigen Konto an.", en: "The node joins and restarts. Then you sign in with your existing account." },
    ],
  },
  {
    id: "connect-node", area: "start", url: "/#/cluster",
    steps: async (page, t) => button("Connect a node")(page, t).click(),
    title: { de: "Verbindungscode erstellen", en: "Create a connection code" },
    intro: { de: "**Cluster und Rollen → Knoten verbinden** zeigt dir alle Wege.", en: "**Cluster and roles → Connect a node** shows every way." },
    marks: [
      { find: (page) => page.getByTestId("connect-node").getByTestId("copy-value").nth(0), de: "OpsTend ist schon installiert: diesen Code auf dessen Startseite einfügen.", en: "OpsTend is installed already: paste this code on its first screen." },
      { find: (page) => page.getByTestId("connect-node").getByTestId("copy-value").nth(1), de: "Noch nicht installiert: Dieser eine Befehl installiert und verbindet.", en: "Not installed yet: this one command installs and connects." },
      { find: (page, t) => page.getByTestId("connect-node").getByRole("link", { name: t("Add a host") }), de: "Oder OpsTend sucht das Gerät im Netz und erledigt alles.", en: "Or let OpsTend find the machine and do it all." },
    ],
  },
  {
    id: "add-host", area: "start", url: "/#/infra/add",
    title: { de: "Host hinzufügen", en: "Add a host" },
    intro: { de: "**Systeme → Host hinzufügen** ist der normale Weg.", en: "**Systems → Add a host** is the usual way." },
    marks: [
      { find: css('[data-zorec="add-lan"]'), de: "Netzsuche: findet Proxmox-, Linux- und wartende OpsTend-Geräte.", en: "Network search: finds Proxmox, Linux and waiting OpsTend machines." },
      { find: css('[data-zorec="add-external"]'), de: "Externer Host (z. B. VPS): wird über das VPN verbunden, das OpsTend findet oder einrichtet.", en: "External host (such as a VPS): connected through the VPN OpsTend finds or sets up." },
      { find: css('[data-zorec="add-command"]'), de: "Lieber selbst: eine Befehlszeile zum Einfügen auf dem Host.", en: "Rather yourself: one command line to paste on the host." },
    ],
  },
  {
    id: "search", area: "start", url: "/#/infra/add",
    steps: async (page) => {
      await page.locator('[data-zorec="add-lan"]').click();
      await page.getByTestId("candidates").getByText("minipc").waitFor();
    },
    title: { de: "Netzsuche", en: "Network search" },
    intro: { de: "Die Suche liest nur öffentliche Begrüßungen in privaten Netzen. Wähle einen Treffer, bestätige seinen Fingerabdruck und melde dich einmal an.", en: "The search only reads public greetings in private networks. Pick a result, confirm its fingerprint and sign in once." },
    marks: [
      { find: field("networks"), de: "Die durchsuchten Netze; weitere kannst du ergänzen.", en: "The networks searched; add more if needed." },
      { find: (page) => page.getByTestId("candidates").locator(".candidate", { hasText: "kammer" }), de: "Ein frisch installiertes OpsTend wartet auf Verbindung: Fingerabdruck bestätigen, Einrichtungscode eingeben.", en: "A freshly installed OpsTend waits to be connected: confirm its fingerprint, enter its setup code." },
      { find: (page) => page.getByTestId("candidates").locator(".candidate", { hasText: "minipc" }), de: "Ein Linux-Host: OpsTend installiert sich per SSH.", en: "A Linux host: OpsTend installs itself over SSH." },
    ],
  },
  {
    id: "external-vpn", area: "start", url: "/#/infra/add",
    steps: async (page, t) => {
      await page.locator('[data-zorec="add-external"]').click();
      await page.locator('input[name="external-address"]').fill("203.0.113.20");
      await button("Next")(page, t).click();
      await button("Yes, this is my host")(page, t).click();
      await page.locator('input[name="vpn-via"]').first().waitFor();
    },
    title: { de: "Externer Host: welches VPN?", en: "External host: which VPN?" },
    intro: { de: "OpsTends eigenes VPN ist der einfachste Weg. Vorhandene VPN-Server und -Netze funktionieren genauso.", en: "OpsTend's own VPN is the simplest way. VPN servers and networks you already run work too." },
    marks: [
      { find: css('label:has(input[value="opstend"])'), de: "OpsTend richtet WireGuard ein und hält es am Laufen (umziehbar, mit Ausfallsicherung).", en: "OpsTend sets up WireGuard and keeps it running (movable, with failover)." },
      { find: css('label:has(input[value="wireguard"])'), de: "Eigener WireGuard-Server (wg-easy, OPNsense, Fritz!Box …): Client-Konfiguration einfügen. Befehlszeilen darin werden abgelehnt.", en: "Your own WireGuard server (wg-easy, OPNsense, Fritz!Box …): paste the client configuration. Lines that run commands are refused." },
      { find: css('label:has(input[value="connected"])'), de: "Der Host ist schon in einem VPN (NetBird, Tailscale, OpenVPN …). OpsTend prüft beide Richtungen.", en: "The host is already in a VPN (NetBird, Tailscale, OpenVPN …). OpsTend checks both directions." },
    ],
  },
  {
    id: "operations", area: "daily", url: "/#/",
    title: { de: "Betrieb", en: "Operations" },
    intro: { de: "Die Startseite zeigt zuerst, was dich braucht.", en: "The start page leads with what needs you." },
    marks: [
      { find: (page, t) => page.getByRole("navigation", { name: t("Main navigation") }), de: "Alle Bereiche. Die Zahl zeigt offene Entscheidungen.", en: "Every area. The number counts open decisions." },
      { find: (page, t) => page.getByText(t("Pending decisions"), { exact: true }), de: "Aufträge, die auf deine Freigabe warten.", en: "Jobs waiting for your approval." },
      { find: css(".zorec-fab"), de: "Zorec: Sein Gesicht zeigt den Zustand deiner Systeme. Klick öffnet den Chat.", en: "Zorec: his face shows how your systems are. Click to chat." },
    ],
  },
  {
    id: "hosts", area: "daily", url: "/#/infra",
    title: { de: "Systeme", en: "Systems" },
    intro: { de: "Proxmox, Linux-Server, VMs, LXC und Container mit denselben Aktionen.", en: "Proxmox, Linux servers, VMs, LXC and containers with the same actions." },
    marks: [
      { find: css('a[data-zorec="add-host"]'), de: "Neuen Host hinzufügen.", en: "Add a new host." },
      { find: (page, t) => page.getByRole("link", { name: t("Proxmox clusters") }).first(), de: "Proxmox-Knoten zu einem HA-Cluster verbinden.", en: "Join Proxmox nodes into an HA cluster." },
      { find: css(".content table"), de: "Auslastung, VMs und Container, Updates und Zustand jedes Hosts. Eine Zeile öffnet die Details.", en: "Load, VMs and containers, updates and state of every host. A row opens its details." },
    ],
  },
  {
    id: "move", area: "daily", url: "/#/apps/mqtt-broker",
    steps: async (page, t) => {
      await button("Move to another host")(page, t).click();
      await page.getByTestId("move-dialog").locator('input[name="move-host"]:not([disabled])').first().check();
    },
    title: { de: "Anwendung umziehen", en: "Move an application" },
    intro: { de: "Die Daten werden kopiert, während die Anwendung läuft; sie stoppt nur für die letzten Änderungen.", en: "Data is copied while the application runs; it only stops for the last changes." },
    marks: [
      { find: (page) => page.getByTestId("move-dialog").locator("fieldset"), de: "Zielhost wählen. Ungeeignete zeigen den Grund.", en: "Choose the new host. Unsuitable ones say why." },
      { find: field("fixed-address"), de: "Optional eine feste Adresse, die künftig mitzieht.", en: "Optionally a fixed address that moves along from now on." },
      { find: button("Create preview"), de: "Erst die Vorschau, dann deine Freigabe.", en: "First the preview, then your approval." },
    ],
  },
  {
    id: "clusters", area: "network", url: "/#/infra/clusters",
    title: { de: "Proxmox-Cluster", en: "Proxmox clusters" },
    intro: { de: "Mehrere Proxmox-Knoten werden hier zu einem HA-Cluster.", en: "Turn several Proxmox nodes into one HA cluster here." },
    marks: [
      { find: css(".content .card"), de: "Jeder Cluster mit Stimmen, Knoten und hochverfügbaren VMs und Containern.", en: "Each cluster with its votes, nodes and highly available VMs and containers." },
    ],
  },
  {
    id: "vpn", area: "network", url: "/#/infra/add",
    steps: addExternalHost,
    title: { de: "Standort-VPN", en: "Site VPN" },
    intro: { de: "Externe Hosts sind per WireGuard verbunden. Der Dienst kann im laufenden Betrieb umziehen und wechselt bei Ausfall selbst.", en: "External hosts are connected with WireGuard. The service can move while running and fails over on its own." },
    marks: [
      { find: button("Relocate"), de: "Den VPN-Dienst auf einen anderen Knoten verlegen; Tunnel bleiben bestehen.", en: "Move the VPN service to another node; tunnels stay up." },
      { find: (page) => page.getByRole("row", { name: /raspi-keller/ }), de: "Externe Hosts mit Richtung und letztem Handshake.", en: "External hosts with direction and last handshake." },
    ],
  },
  {
    id: "topology", area: "network", url: "/#/network/topology?layers=physical,network", wait: 5000,
    title: { de: "Netzwerkplan", en: "Network diagram" },
    intro: { de: "Der Plan entsteht aus UniFi, Proxmox und Linux und wird mit excaliplant gezeichnet. Elemente sind anklickbar.", en: "The diagram comes from UniFi, Proxmox and Linux and is drawn with excaliplant. Elements are clickable." },
    marks: [
      { find: css(".content .tabs, .content [role=tablist]"), de: "Übersicht, Geräte, Clients, Netze, Pfadprüfung und VPN.", en: "Overview, devices, clients, networks, path check and VPN." },
      { find: css(".topo"), de: "Der Plan; Ebenen für Verkabelung, Netze und Zugriff.", en: "The diagram, with layers for cabling, networks and access." },
    ],
  },
  {
    id: "zorec", area: "settings", url: "/#/",
    steps: async (page) => {
      await page.locator(".zorec-fab").click();
      await page.locator("#zorec-q").fill("Was ist los?");
      await page.keyboard.press("Enter");
      await page.waitForTimeout(1500);
    },
    title: { de: "Zorec", en: "Zorec" },
    intro: { de: "Zorec beantwortet Fragen, öffnet Seiten, zeigt, füllt aus, zeichnet und bereitet Aufträge vor. Ohne Sprachmodell antwortet er nach Regeln. Alle Gesichter: [Gesten](../../de/zorec.md).", en: "Zorec answers, opens pages, points, fills in, draws and prepares jobs. Without a model he answers with rules. All faces: [gestures](../../zorec.md)." },
    marks: [
      { find: (page) => page.getByTestId("zorec-gesture"), de: "Sein Gesicht zeigt, was er gerade tut.", en: "His face shows what he is doing." },
      { find: css(".zorec header .seg"), de: "**Lesen** schaut nur. **Ändern** lässt ihn Aufträge vorbereiten, die du freigibst.", en: "**Read** only looks. **Change** lets him prepare jobs you approve." },
      { find: css("#zorec-q"), de: "Frag nach Diensten, Geräten oder Aufträgen. Tastenkürzel: Strg+Umschalt+K.", en: "Ask about services, devices or jobs. Shortcut: Ctrl+Shift+K." },
    ],
  },
  {
    id: "own-backup", area: "settings", url: "/#/settings?tab=recovery",
    title: { de: "OpsTend selbst sichern", en: "Back up OpsTend itself" },
    intro: {
      de: "Einmal einrichten, gleich nach der Installation: Damit kommt OpsTend zurück, wenn zu viele Controller verloren sind. Alles Weitere: [Wiederherstellung](../../de/wiederherstellung.md).",
      en: "Set it up once, right after the installation: it brings OpsTend back when too many controllers are lost. More: [disaster recovery](../../disaster-recovery.md).",
    },
    marks: [
      { find: text("OpsTend's own backup"), de: "Konten, Einstellungen, Apps und Geheimnisse, verschlüsselt gesichert.", en: "Accounts, settings, apps and secrets, saved encrypted." },
      { find: button("Create recovery code"), de: "Der Code erscheint **nur einmal**. Lege ihn in deinen Passwortmanager; ohne ihn öffnet niemand eine Kopie.", en: "The code appears **only once**. Put it into your password manager; nobody opens a copy without it." },
      { find: text("Key for stored secrets"), de: "Den Schlüssel für alle gespeicherten Geheimnisse ersetzen, etwa nach dem Entfernen eines Rechners.", en: "Replace the key for all stored secrets, for example after removing a machine." },
      { find: text("When something is lost"), de: "Die zwei Befehle für den Ernstfall.", en: "The two commands for the day it matters." },
    ],
  },
  {
    id: "offsite", area: "settings", url: "/#/settings?tab=offsite", steps: async (page, t) => button("Set up storage")(page, t).click(),
    title: { de: "Backups außer Haus", en: "Backups outside the fleet" },
    intro: {
      de: "Eine verschlüsselte Kopie jedes neuesten Backups in S3 oder auf einem SFTP-Server anderswo. Alles Weitere: [Backups](../../backups.md#outside-the-fleet).",
      en: "An encrypted copy of every newest backup in S3 or on an SFTP server elsewhere. More: [backups](../../backups.md#outside-the-fleet).",
    },
    marks: [
      { find: (page, t) => page.getByRole("group", { name: t("Kind of storage") }), de: "S3-Speicher oder ein eigener Server per SFTP.", en: "S3 storage, or a server of yours over SFTP." },
      { find: field("offsite-keep-daily"), de: "Wie viele tägliche, wöchentliche und monatliche Kopien bleiben.", en: "How many daily, weekly and monthly copies stay." },
      { find: button("Check and save"), de: "OpsTend probiert den Speicher aus, bevor es ihn merkt. Ein neuer Speicher bekommt ein Passwort, das nur einmal erscheint.", en: "OpsTend tries the storage before it keeps it. A new repository gets a password that appears only once." },
    ],
  },
  {
    id: "ai", area: "settings", url: "/#/settings?tab=ai",
    title: { de: "Zorec und KI", en: "Zorec and AI" },
    intro: { de: "Modelle, Berechtigungen, Befehlsausführung und die automatische Modellsuche.", en: "Models, permissions, running commands and the automatic model search." },
    marks: [
      { find: text("Works without AI"), de: "Diese Funktionen brauchen nie ein Modell.", en: "These never need a model." },
      { find: text("Models"), de: "Lokale Modelle, API-Schlüssel oder Abos. Schlüssel werden verschlüsselt gespeichert.", en: "Local models, API keys or subscriptions. Keys are stored encrypted." },
    ],
  },
  {
    id: "api", area: "settings", url: "/#/settings?tab=api",
    title: { de: "API-Zugang", en: "API access" },
    intro: { de: "Für Skripte und `opstend apply`. Alles Weitere: [API-Referenz](../../reference/api.md).", en: "For scripts and `opstend apply`. More: [API reference](../../reference/api.md)." },
    marks: [
      { find: field("token-name"), de: "Ein sprechender Name.", en: "A name that tells what it is for." },
      { find: field("token-role"), de: "Rechte: nur lesen, bedienen oder verwalten.", en: "Rights: read only, operate or administer." },
      { find: button("Create token"), de: "Das Token wird genau einmal angezeigt.", en: "The token is shown exactly once." },
    ],
  },
];

/** Open a view in `lang` and return the located elements of its marks. */
export async function openView(page, view, lang, catalog) {
  const t = (value) => {
    if (lang === "en") return value;
    if (!(value in catalog)) throw new Error(`guide uses a text the app does not have: ${value}`);
    return catalog[value];
  };
  if (view.before) await view.before(page, lang);
  await page.goto("/#/jobs");
  await page.goto(view.url);
  if (view.steps) await view.steps(page, t);
  if (view.wait) await page.waitForTimeout(view.wait);
  const found = [];
  for (const [index, mark] of view.marks.entries()) {
    const element = mark.find(page, t).first();
    await element.waitFor({ state: "visible", timeout: 15_000 }).catch(() => {
      throw new Error(`guide view "${view.id}": element of mark ${index + 1} is not on the page any more`);
    });
    found.push(element);
  }
  return found;
}
