// The areas of the app in their one order, and how many of them the navigation shows. The
// rule asks for the room there is, never for the kind of device (docs/design-look.md, section 8).
type Translate = (text: string) => string;

export interface Area {
  /** Short name in the register: "nav/systems". */
  id: string;
  path: string;
  icon: string;
  name: string;
  /** Under the sign of the short navigation. */
  short: string;
  /** The heading above it in the full rail. */
  group?: string;
  /** First parts of other addresses that belong to it: "/hosts". */
  also?: string[];
  /** Never in the short navigation, always under "More". */
  aside?: boolean;
}

/** All areas of a person who sees the fleet. An area is added here and nowhere else. */
export function areas(t: Translate, admin: boolean): Area[] {
  const [infrastructure, care] = [t("Infrastructure"), t("Care")];
  return [
    { id: "operations", path: "/", icon: "ops", name: t("Operations"), short: t("Ops") },
    { id: "systems", path: "/infra", icon: "server", name: t("Systems"), short: t("Systems"), group: infrastructure, also: ["/hosts", "/guests", "/devices"] },
    { id: "applications", path: "/apps", icon: "box", name: t("Applications"), short: t("Apps"), group: infrastructure },
    { id: "jobs", path: "/jobs", icon: "list", name: t("Jobs and log"), short: t("Jobs"), group: care },
    { id: "network", path: "/network", icon: "network", name: t("Network"), short: t("Network"), group: infrastructure },
    { id: "security", path: "/security", icon: "shield", name: t("Security"), short: t("Security"), group: care },
    { id: "updates", path: "/updates", icon: "refresh", name: t("Updates"), short: t("Updates"), group: care },
    ...(admin ? [{ id: "subscriptions", path: "/subscriptions", icon: "card", name: t("Subscriptions"), short: t("Subscriptions"), group: care }] : []),
    { id: "cluster", path: "/cluster", icon: "cluster", name: t("Cluster and roles"), short: t("Cluster"), group: "OpsTend" },
    { id: "settings", path: "/settings", icon: "settings", name: t("Settings"), short: t("Settings"), group: "OpsTend" },
    { id: "my-keys", path: "/keys", icon: "link", name: t("My API keys"), short: t("My API keys"), group: "OpsTend", aside: true },
    { id: "sheet", path: "/sheet", icon: "map", name: t("Your fleet on one sheet"), short: t("Sheet"), group: t("Help"), aside: true },
    { id: "my-subscriptions", path: "/subscriptions/mine", icon: "card", name: t("My subscriptions"), short: t("My subscriptions"), group: "OpsTend", aside: true },
  ];
}

/** The areas of a person who only makes keys for the AI models: nothing of the fleet. */
export const ownAreas = (t: Translate): Area[] => [
  { id: "my-keys", path: "/", icon: "link", name: t("My API keys"), short: t("My API keys") },
  { id: "my-subscriptions", path: "/subscriptions/mine", icon: "card", name: t("My subscriptions"), short: t("My subscriptions") },
  { id: "account", path: "/account", icon: "settings", name: t("Account"), short: t("Account") },
];

export type Room =
  | { kind: "full" }
  /** `row`: how high one is, in pixels. */
  | { kind: "narrow"; row: number; places: number }
  | { kind: "bar"; places: number };

/** The logo above the narrow rail, and the gap between its rows. */
const LOGO = 76;
const GAP = 4;
const PLACE = 76;
const LEAST = 3;

export function room(width: number, height: number): Room {
  if (width >= 1100) return { kind: "full" };
  if (width < 700) return { kind: "bar", places: Math.floor(width / PLACE) };
  const row = height < 600 ? 54 : 66;
  return { kind: "narrow", row, places: Math.floor((height - LOGO) / (row + GAP)) };
}

/** What stands in the navigation and what waits under "More". */
export function split(all: Area[], there: Room): { shown: Area[]; more: Area[] } {
  const short = all.filter((area) => !area.aside);
  if (there.kind === "full" || (short.length === all.length && short.length <= there.places)) return { shown: all, more: [] };
  const shown = short.slice(0, Math.max(LEAST, there.places - 1));
  return { shown, more: all.filter((area) => !shown.includes(area)) };
}

/** The area a page belongs to: the one with the longest address that leads there. */
export function currentArea(all: Area[], path: string): Area | undefined {
  const within = (start: string) => path === start || (start !== "/" && path.startsWith(`${start}/`));
  const leads = (area: Area) => [area.path, ...(area.also ?? [])].filter(within).reduce((most, start) => Math.max(most, start.length), 0);
  return all.reduce<Area | undefined>((best, area) => (leads(area) > (best ? leads(best) : 0) ? area : best), undefined);
}
