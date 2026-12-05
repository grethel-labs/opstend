import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

// Every page of the app: accessibility.spec.ts checks each with axe (WCAG 2.2 A and AA)
// in both languages; mobile.spec.ts checks each on a phone. A page added to the app
// belongs in this list.
export const PAGES = [
  "/",
  "/infra",
  "/infra/add",
  "/infra/clusters",
  "/hosts/linux:edge-01",
  "/guests/pve:home:101",
  "/devices/unifi:ap1",
  "/apps",
  "/apps?tab=sandboxes",
  "/apps?tab=system",
  "/apps/new",
  "/apps/write",
  "/apps/mqtt-broker",
  "/apps/kuma",
  "/apps/install/whoami",
  "/network",
  "/network/topology",
  "/network/devices",
  "/network/clients",
  "/network/vlans",
  "/network/path",
  "/network/vpn",
  "/network/sources",
  "/security",
  "/updates",
  "/jobs",
  "/cluster",
  ...["automation", "ai", "connections", "api", "notifications", "secrets", "entry", "users", "signin", "recovery", "offsite", "general"].map(
    (tab) => `/settings?tab=${tab}`,
  ),
];

export async function settled(page: Page, path: string) {
  await page.goto(`/#${path}`);
  await page.locator("main h1, main [role=heading][aria-level='1']").first().waitFor({ timeout: 15_000 });
  // Let data arrive and pages render what they load.
  await page.waitForLoadState("networkidle").catch(() => undefined);
}

export async function violations(page: Page) {
  const result = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    // Diagrams are drawn by a library as one image with its own text alternative.
    .exclude(".diagram-canvas svg")
    .analyze();
  return result.violations.map((v) => ({
    rule: v.id,
    impact: v.impact,
    help: v.help,
    nodes: v.nodes.slice(0, 3).map((n) => n.target.join(" ")),
  }));
}
