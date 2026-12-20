// How the shop page sorts what the server's overview gives it. Pure functions, no ids.
import type { Program, Segment } from "./types";

export type Query = { q: string; cat: string };
export type Filter = Query & { seg: Segment };

export const isInstalled = (p: Program) => p.instances.length > 0;
export const inSandbox = (p: Program) => p.instances.some((i) => i.environment === "sandbox");
export const withUpdate = (p: Program) => p.instances.some((i) => i.update !== null);

const fold = (s: string) => s.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

function matches(p: Program, { q, cat }: Query) {
  if (cat !== "all" && p.category !== cat) return false;
  const words = fold(q).split(/\s+/).filter(Boolean);
  if (words.length === 0) return true;
  const hay = fold([p.name, p.description, p.publisher ?? "", p.category].join(" "));
  return words.every((w) => hay.includes(w));
}

const inSegment = (p: Program, seg: Segment) =>
  seg === "all" || (seg === "installed" && isInstalled(p)) || (seg === "available" && !isInstalled(p)) || (seg === "updates" && withUpdate(p)) || (seg === "sandboxes" && inSandbox(p));

export const filterPrograms = (all: Program[], f: Filter) => all.filter((p) => matches(p, f) && inSegment(p, f.seg));

export function sections(all: Program[]) {
  return { installed: all.filter(isInstalled), available: all.filter((p) => !isInstalled(p)) };
}

/** The numbers on the filter buttons: they follow search and category, not the filter itself. */
export function counts(all: Program[], query: Query): Record<Segment, number> {
  const base = all.filter((p) => matches(p, query));
  return {
    all: base.length,
    installed: base.filter(isInstalled).length,
    available: base.filter((p) => !isInstalled(p)).length,
    updates: base.filter(withUpdate).length,
    sandboxes: base.filter(inSandbox).length,
  };
}

export function categories(all: Program[]) {
  const n = new Map<string, number>();
  for (const p of all) n.set(p.category, (n.get(p.category) ?? 0) + 1);
  return [...n].map(([name, count]) => ({ name, count })).sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
}

const SPECIAL: Record<string, string> = { ai: "AI", iot: "IoT" };
/** The English name of a category id from the catalog ("ai" -> "AI", "office" -> "Office"). */
export const categoryLabel = (id: string) => SPECIAL[id.toLowerCase()] ?? id.charAt(0).toUpperCase() + id.slice(1);
