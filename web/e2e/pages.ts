import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";

// Every page of the app: accessibility.spec.ts checks each with axe (WCAG 2.2 A and AA)
// in both languages; mobile.spec.ts checks each on a phone. A page added to the app
// belongs in this list.
export const PAGES = [
  "/",
  "/sheet",
  "/infra",
  "/infra/add",
  "/infra/clusters",
  "/hosts/linux:edge-01",
  "/hosts/linux:nuc-a",
  "/guests/pve:home:101",
  "/devices/unifi:ap1",
  "/apps",
  "/apps?filter=sandboxes",
  "/apps?filter=waiting",
  "/apps/system",
  "/apps/sources",
  "/apps/add",
  "/apps/add?tab=compare",
  "/apps/program/whoami",
  "/apps/new",
  "/apps/write",
  "/apps/mqtt-broker",
  "/apps/media-library?tab=config",
  "/apps/kuma",
  "/apps/push?tab=topics",
  "/apps/push?tab=settings",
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
  "/island",
  "/jobs",
  "/jobs?tab=log",
  "/cluster",
  "/keys",
  "/subscriptions",
  "/subscriptions/mine",
  ...["automation", "ai", "connections", "api", "notifications", "secrets", "entry", "users", "signin", "recovery", "storage", "general", "inference"].map(
    (tab) => `/settings?tab=${tab}`,
  ),
];

export async function settled(page: Page, path: string) {
  await page.goto(`/#${path}`);
  await page.locator("main h1, main [role=heading][aria-level='1']").first().waitFor({ timeout: 15_000 });
  // Let data arrive and pages render what they load.
  await page.waitForLoadState("networkidle").catch(() => undefined);
}

/** Approve the preview a changed setting opened, and wait until its job has run. */
export async function approveChange(page: Page, says: string | RegExp = "→") {
  const dialog = page.getByRole("dialog");
  await dialog.getByText(says).first().waitFor();
  const approved = page.waitForResponse((r) => r.url().endsWith("/approve") && r.ok());
  await dialog.getByRole("button", { name: "Approve and run" }).click();
  const { id } = await (await approved).json();
  // The preview, not "the" dialog: the one the change was asked in may stand under it until the job ran.
  // `[open]`: a closed one is still seen going out, as a picture.
  await page.locator('[data-el="job-preview"][open]').waitFor({ state: "detached" });
  for (;;) {
    const { job } = await (await page.request.get(`/api/jobs/${id}`)).json();
    if (job.state === "succeeded") return;
    if (["failed", "rolled_back"].includes(job.state)) throw new Error(`the change failed: ${job.message}`);
    await page.waitForTimeout(100);
  }
}

export async function violations(page: Page) {
  // What is still coming in is half transparent; the colours count once it stands.
  await page.evaluate(() => Promise.allSettled([...document.querySelectorAll("[data-enter]")].flatMap((node) => node.getAnimations()).map((a) => a.finished)));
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

/** How far the page scrolls sideways, and visible elements that stick out of the screen
 * (some engines clip them instead of scrolling; tables scroll inside their own box). The
 * pannable network map is the one exception: what is zoomed beyond its frame is clipped on purpose. */
export async function sticksOut(page: Page) {
  return page.evaluate(() => {
    const width = window.innerWidth;
    const out: string[] = [];
    for (const el of document.querySelectorAll<HTMLElement>("body *")) {
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height || box.right <= width + 1) continue;
      if (el.closest("[data-pannable]")) continue;
      let scrolls = false;
      for (let up = el.parentElement; up && !scrolls; up = up.parentElement) {
        scrolls = /(auto|scroll)/.test(getComputedStyle(up).overflowX);
      }
      if (!scrolls && el.children.length === 0) out.push(`${el.tagName.toLowerCase()} "${(el.textContent ?? "").trim().slice(0, 40)}" ends at ${Math.round(box.right)} px`);
    }
    return { overflow: document.documentElement.scrollWidth - width, out };
  });
}
