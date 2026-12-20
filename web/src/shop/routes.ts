// Where the shop lives: /apps, /apps/program/{id}, /apps/install/{program}, /apps/add, /apps/sources, /apps/system.
export const PREFIX = "/apps";

/** An address of the shop. Ids go through encodeURIComponent (a program id may hold an "@"). */
export const shopPath = (rest = "") => `${PREFIX}${rest}`;
export const programPath = (id: string) => shopPath(`/program/${encodeURIComponent(id)}`);
export const installPath = (id: string, variant?: string) =>
  shopPath(`/install/${encodeURIComponent(id)}${variant ? `?variant=${encodeURIComponent(variant)}` : ""}`);

/** The new place of an address of the old five-tab page (`/apps?tab=…`), or null when it is the page itself. */
export function oldTabTarget(tab: string | null): string | null {
  switch (tab) {
    case "catalog": return shopPath("?filter=available");
    case "sandboxes": return shopPath("?filter=sandboxes");
    case "system": return shopPath("/system");
    case "discovery": return shopPath("/add?tab=compare");
    default: return null; // "installed" and no tab: the page
  }
}
