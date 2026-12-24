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

const FRESH = { user: null, setup: true, joining: false, needs_code: true, node: { name: "living-room", address: "192.168.1.20" }, demo: false, version: "1.0.0" };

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
  start: { en: "Set up and connect" },
  services: services.title,
  daily: { en: "Daily operation" },
  network: { en: "Network and clusters" },
  settings: { en: "Zorec, settings and API" },
};

/** Longer text before and after an area's pictures. */
const install = {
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
  start: { lead: install, tail: { en: "" } },
  services: { lead: services.lead, tail: services.tail },
};

export const views = [
  ...services.views.map((view) => ({ ...view, area: "services" })),
  {
    id: "first-start", area: "start", url: "/#/setup?code=ABCD-EFGH-JKMN", before: freshNode,
    title: { en: "First start" },
    intro: {
      en: "After the installation, open the link the installer prints. It carries the setup code; without it nobody can take over the machine.",
    },
    marks: [
      { find: css('[data-el="setup/way/new"]'), en: "**A new OpsTend:** the first machine. You create your account." },
      { find: css('[data-el="setup/way/join"]'), en: "**Connect:** the machine becomes another node of your existing OpsTend." },
      { find: css('[data-el="setup/way/restore"]'), en: "**Restore:** every controller is lost; the machine takes over from OpsTend's copy outside the fleet." },
    ],
  },
  {
    id: "restore-outside", area: "start", url: "/#/setup?code=ABCD-EFGH-JKMN", before: freshNode,
    steps: async (page) => page.locator('[data-el="setup/way/restore"]').click(),
    title: { en: "Restore from the storage outside the fleet" },
    intro: { en: "You need the storage's details, the repository password and the recovery code. They are used for this restore only." },
    marks: [
      { find: css('[data-el="storage/fields/kind"]'), en: "S3, SFTP, WebDAV, Internxt, rclone or REST, as in **Settings → Storage**." },
      { find: field("storage-password"), en: "The repository password OpsTend showed when the storage was set up." },
      { find: button("Look for copies"), en: "Lists the copies there, newest first. Then enter the recovery code and restore." },
    ],
  },
  {
    id: "join", area: "start", url: "/#/setup?code=ABCD-EFGH-JKMN", before: freshNode,
    steps: async (page) => page.locator('[data-el="setup/way/join"]').click(),
    title: { en: "Connect to an existing OpsTend" },
    intro: { en: "All you need is one connection code." },
    marks: [
      { find: css(".setup-how"), en: "Where to get the code in your existing OpsTend." },
      { find: field("connection-code"), en: "Paste the code. It works once, for 30 minutes." },
      { find: button("Connect"), en: "The node joins and restarts. Then you sign in with your existing account." },
    ],
  },
  {
    id: "connect-node", area: "start", url: "/#/cluster",
    steps: async (page, t) => button("Connect a node")(page, t).click(),
    title: { en: "Create a connection code" },
    intro: { en: "**Cluster and roles → Connect a node** shows every way." },
    marks: [
      { find: (page) => page.getByTestId("connect-node").getByTestId("copy-value").nth(0), en: "OpsTend is installed already: paste this code on its first screen." },
      { find: (page) => page.getByTestId("connect-node").getByTestId("copy-value").nth(1), en: "Not installed yet: this one command installs and connects." },
      { find: (page, t) => page.getByTestId("connect-node").getByRole("link", { name: t("Add a host") }), en: "Or let OpsTend find the machine and do it all." },
    ],
  },
  {
    id: "add-host", area: "start", url: "/#/infra/add",
    title: { en: "Add a host" },
    intro: { en: "**Systems → Add a host** is the usual way." },
    marks: [
      { find: css('[data-el="systems/add/way/lan"]'), en: "Network search: finds Proxmox, Linux and waiting OpsTend machines." },
      { find: css('[data-el="systems/add/way/external"]'), en: "External host (such as a VPS): connected through the VPN OpsTend finds or sets up." },
      { find: css('[data-el="systems/add/way/command"]'), en: "Rather yourself: one command line to paste on the host." },
    ],
  },
  {
    id: "search", area: "start", url: "/#/infra/add",
    steps: async (page) => {
      await page.locator('[data-el="systems/add/way/lan"]').click();
      await page.getByTestId("candidates").getByText("minipc").waitFor();
    },
    title: { en: "Network search" },
    intro: { en: "The search only reads public greetings in private networks. Pick a result, confirm its fingerprint and sign in once." },
    marks: [
      { find: field("networks"), en: "The networks searched; add more if needed." },
      { find: (page) => page.getByTestId("candidates").locator("li", { hasText: "storeroom" }), en: "A freshly installed OpsTend waits to be connected: confirm its fingerprint, enter its setup code." },
      { find: (page) => page.getByTestId("candidates").locator("li", { hasText: "minipc" }), en: "A Linux host: OpsTend installs itself over SSH." },
    ],
  },
  {
    id: "external-vpn", area: "start", url: "/#/infra/add",
    steps: async (page, t) => {
      await page.locator('[data-el="systems/add/way/external"]').click();
      await page.locator('input[name="external-address"]').fill("203.0.113.20");
      await button("Next")(page, t).click();
      await button("Yes, this is my host")(page, t).click();
      await page.locator('input[name="vpn-via"]').first().waitFor();
    },
    title: { en: "External host: which VPN?" },
    intro: { en: "OpsTend's own VPN is the simplest way. VPN servers and networks you already run work too." },
    marks: [
      { find: css('label:has(input[value="opstend"])'), en: "OpsTend sets up WireGuard and keeps it running (movable, with failover)." },
      { find: css('label:has(input[value="wireguard"])'), en: "Your own WireGuard server (wg-easy, OPNsense, Fritz!Box …): paste the client configuration. Lines that run commands are refused." },
      { find: css('label:has(input[value="connected"])'), en: "The host is already in a VPN (NetBird, Tailscale, OpenVPN …). OpsTend checks both directions." },
    ],
  },
  {
    id: "operations", area: "daily", url: "/#/",
    title: { en: "Operations" },
    intro: { en: "The start page leads with what needs you." },
    marks: [
      { find: (page, t) => page.getByRole("navigation", { name: t("Main navigation") }), en: "Every area. The number counts open decisions." },
      { find: (page, t) => page.getByText(t("Pending decisions"), { exact: true }), en: "Jobs waiting for your approval." },
      { find: css(".zorec-fab"), en: "Zorec: his face shows how your systems are. Click to chat." },
    ],
  },
  {
    id: "hosts", area: "daily", url: "/#/infra",
    title: { en: "Systems" },
    intro: { en: "Proxmox, Linux servers, VMs, LXC and containers with the same actions." },
    marks: [
      { find: css('a[data-el="systems/add"]'), en: "Add a new host." },
      { find: (page, t) => page.getByRole("link", { name: t("Proxmox clusters") }).first(), en: "Join Proxmox nodes into an HA cluster." },
      { find: css('[data-testid="host-boxes"]'), en: "Each host as a box with what runs on it, then load and updates. A name opens its details." },
    ],
  },
  {
    id: "move", area: "daily", url: "/#/apps/mqtt-broker",
    steps: async (page, t) => {
      await page.locator('[data-testid="app-actions"] summary').click();
      await button("Move to another host")(page, t).click();
      await page.getByTestId("move-dialog").locator('input[name="move-host"]:not([disabled])').first().check();
    },
    title: { en: "Move an application" },
    intro: { en: "Data is copied while the application runs; it only stops for the last changes." },
    marks: [
      { find: (page) => page.getByTestId("move-dialog").getByRole("radiogroup"), en: "Choose the new host. Unsuitable ones say why." },
      { find: field("fixed-address"), en: "Optionally a fixed address that moves along from now on." },
      { find: button("Create preview"), en: "First the preview, then your approval." },
    ],
  },
  {
    id: "clusters", area: "network", url: "/#/infra/clusters",
    title: { en: "Proxmox clusters" },
    intro: { en: "Turn several Proxmox nodes into one HA cluster here." },
    marks: [
      { find: css(".content .card"), en: "Each cluster with its votes, nodes and highly available VMs and containers." },
    ],
  },
  {
    id: "vpn", area: "network", url: "/#/infra/add",
    steps: addExternalHost,
    title: { en: "Site VPN" },
    intro: { en: "External hosts are connected with WireGuard. The service can move while running and fails over on its own." },
    marks: [
      { find: button("Relocate"), en: "Move the VPN service to another node; tunnels stay up." },
      { find: (page) => page.getByRole("row", { name: /raspi-cellar/ }), en: "External hosts with direction and last handshake." },
    ],
  },
  {
    id: "topology", area: "network", url: "/#/network/topology?layers=physical,network", wait: 5000,
    title: { en: "Network diagram" },
    intro: { en: "The diagram comes from your network sources, Proxmox and Linux and is drawn with excaliplant. Elements are clickable." },
    marks: [
      { find: css(".content .tabs, .content [role=tablist]"), en: "Overview, devices, clients, networks, path check, VPN and the network sources." },
      { find: css(".topo"), en: "The diagram, with layers for cabling, networks and access." },
    ],
  },
  {
    id: "network-sources", area: "network", url: "/#/network/sources",
    title: { en: "Network sources" },
    intro: { en: "Everything OpsTend knows about the network comes from its sources: UniFi, SNMP switches, OPNsense, OpenWrt, MikroTik and Linux routers. Several at once are joined into one picture." },
    marks: [
      { find: (page) => page.getByTestId("source-snmp-basement"), en: "Each source with its interface, what it reads, what it can change and how its last read went." },
      { find: button("Add a network source"), en: "Add a controller, firewall, router or switch; the form asks for what that kind needs." },
    ],
  },
  {
    id: "zorec", area: "settings", url: "/#/",
    steps: async (page, t) => {
      await page.locator(".zorec-fab").click();
      await page.locator("#zorec-q").fill(t("Which updates are available?"));
      await page.keyboard.press("Enter");
      await page.waitForTimeout(1500);
    },
    title: { en: "Zorec" },
    intro: { en: "Zorec answers, opens pages, points, fills in, draws and prepares jobs. Without a model he answers with rules. All faces: [gestures](../../zorec.md)." },
    marks: [
      { find: (page) => page.getByTestId("zorec-gesture"), en: "His face shows what he is doing." },
      { find: css(".zorec header .seg"), en: "**Read** only looks. **Change** lets him prepare jobs you approve." },
      { find: css("#zorec-q"), en: "Ask about services, devices or jobs. Shortcut: Ctrl+Shift+K." },
    ],
  },
  {
    id: "own-backup", area: "settings", url: "/#/settings?tab=recovery",
    title: { en: "Back up OpsTend itself" },
    intro: {
      en: "Set it up once, right after the installation: it brings OpsTend back when too many controllers are lost. More: [disaster recovery](../../disaster-recovery.md).",
    },
    marks: [
      { find: text("OpsTend's own backup"), en: "Accounts, settings, apps and secrets, saved encrypted." },
      { find: button("Create recovery code"), en: "The code appears **only once**. Put it into your password manager; nobody opens a copy without it." },
      { find: text("Key for stored secrets"), en: "Replace the key for all stored secrets, for example after removing a machine." },
      { find: text("When something is lost"), en: "The two commands for the day it matters." },
    ],
  },
  {
    id: "offsite", area: "settings", url: "/#/settings?tab=storage", steps: async (page, t) => button("Add storage")(page, t).click(),
    title: { en: "Backups outside the fleet" },
    intro: {
      en: "An encrypted copy of every newest backup in S3, on an SFTP, WebDAV or REST server, in Internxt or in any rclone storage, elsewhere. More: [backups](../../backups.md#outside-the-fleet).",
    },
    marks: [
      { find: (page, t) => page.getByRole("group", { name: t("Kind of storage") }), en: "S3, SFTP, WebDAV, Internxt, rclone or a REST server." },
      { find: field("storage-append_only"), en: "Tick it if the server refuses deleting: OpsTend then never thins out its copies there." },
      { find: button("Check and save"), en: "OpsTend tries the storage before it keeps it. A new repository gets a password that appears only once." },
    ],
  },
  {
    id: "ai", area: "settings", url: "/#/settings?tab=ai",
    title: { en: "Zorec and AI" },
    intro: { en: "Models, permissions, running commands and the automatic model search." },
    marks: [
      { find: text("Works without AI"), en: "These never need a model." },
      { find: text("Models"), en: "Local models, API keys or subscriptions. Keys are stored encrypted." },
      { find: text("Model service run by OpsTend"), en: "Or OpsTend runs a model on a host of yours: one job from the download to Zorec using it. More: [Zorec's model](../../model-service.md)." },
    ],
  },
  {
    id: "api", area: "settings", url: "/#/settings?tab=api",
    title: { en: "API access" },
    intro: { en: "For scripts and `opstend apply`. More: [API reference](../../reference/api.md)." },
    marks: [
      { find: field("token-name"), en: "A name that tells what it is for." },
      { find: field("token-role"), en: "Rights: read only, operate or administer." },
      { find: button("Create token"), en: "The token is shown exactly once." },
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
