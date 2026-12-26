/** The mood of the corner button, derived from the state of the systems. */
import type { MoodName } from "./art";

export const SLEEP_AFTER_MS = 45_000;
export const RECOVERY_MS = 15_000;

export type FleetState = {
  incidents: { target: string; state: string }[];
  unhealthy: { id: string; health: string }[];
  offline_hosts: string[];
  decisions: unknown[];
  working: { category: string }[];
};

/** Independent problems: one per target, whether an incident or a health check reports it. */
export function problems(state: FleetState): Map<string, "offline" | "warning"> {
  const out = new Map<string, "offline" | "warning">();
  for (const host of state.offline_hosts) out.set(`host/${host}`, "offline");
  for (const s of state.unhealthy) out.set(`service/${s.id}`, s.health === "critical" ? "offline" : "warning");
  for (const i of state.incidents) if (i.state !== "resolved" && !out.has(i.target)) out.set(i.target, "warning");
  return out;
}

export type Mood = { mood: MoodName; count: number };

/** Problems first, then running work, then decisions; calm only when there is nothing. */
export function moodFor(state: FleetState, recovering: boolean): Mood {
  const open = problems(state);
  if (open.size > 1) return { mood: "critical", count: open.size };
  if (open.size === 1) return { mood: open.values().next().value === "offline" ? "offline" : "warning", count: 1 };
  if (state.working.some((j) => j.category === "patch" || j.category === "upgrade" || j.category === "opstend")) return { mood: "maintenance", count: state.working.length };
  if (state.working.length) return { mood: "working", count: state.working.length };
  if (state.decisions.length) return { mood: "approval", count: state.decisions.length };
  if (recovering) return { mood: "recovered", count: 0 };
  return { mood: "quiet", count: 0 };
}
