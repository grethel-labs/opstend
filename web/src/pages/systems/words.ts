// How a machine and what runs on it are told: the state as a word, and how urgent it is.
import type { Guest, Health, Host } from "../../api";
import type { ElementState } from "../../elements";
import type { Tone } from "../../elements";
import { useT } from "../../lib";

type Told = { tone: Tone; word: string };

const HEALTH: Record<Health, { tone: Tone; state: ElementState; rank: number }> = {
  critical: { tone: "bad", state: "problem", rank: 0 },
  warning: { tone: "warn", state: "warning", rank: 1 },
  unknown: { tone: "plain", state: "warning", rank: 2 },
  maintenance: { tone: "info", state: "busy", rank: 3 },
  ok: { tone: "ok", state: "ok", rank: 4 },
};

export function useStates() {
  const t = useT();
  const health: Record<Health, string> = { ok: t("Healthy"), warning: t("Warning"), critical: t("Failing"), unknown: t("Unknown"), maintenance: t("Maintenance") };
  return {
    host: (h: Host): Told => ({ tone: HEALTH[h.health].tone, word: h.stale ? `${health[h.health]} · ${t("Data stale")}` : health[h.health] }),
    guest: (g: Guest): Told => g.template ? { tone: "plain", word: t("Template") }
      : g.state === "running" ? { tone: "ok", word: t("Running") }
      : g.state === "paused" ? { tone: "warn", word: t("Paused") }
      : { tone: "plain", word: g.state === "stopped" ? t("Stopped") : t("Unknown") },
  };
}

export const hostState = (h: Host): ElementState => HEALTH[h.health].state;

const rank = (h: Host) => (h.stale ? Math.min(2, HEALTH[h.health].rank) : HEALTH[h.health].rank);

/** The ones with a problem first; as urgent as each other, by name, so nothing jumps when the
 * data comes again. */
export const byUrgency = (a: Host, b: Host) => rank(a) - rank(b) || a.name.localeCompare(b.name);

export const guestKind = (g: Guest) => ({ vm: "VM", lxc: "LXC", container: "Container" })[g.kind];
