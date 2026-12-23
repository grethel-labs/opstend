// What a job's state is called, and how far it is on its way: proposed, approved, run, checked.
import type { Job } from "../api";
import type { ElementState, Tone } from "../elements";
import { useT } from "../lib";

/** A job that waits for a person: for an approval, or for its time. */
export const waits = (j: Job) => j.state === "awaiting_approval" || (j.state === "scheduled" && j.not_before !== null && new Date(j.not_before) > new Date());

/** How many of the four stations are behind a job; the next one is where it stands. */
const BEHIND: Record<string, number> = {
  previewed: 1, awaiting_approval: 1, scheduled: 2, running: 2, verifying: 3, succeeded: 4, failed: 2, rolled_back: 2, rejected: 1, cancelled: 1,
};

export const behind = (state: string) => BEHIND[state] ?? 1;

export const rowState = (state: string): ElementState =>
  ({ awaiting_approval: "warning", running: "busy", verifying: "busy", succeeded: "ok", failed: "problem", rolled_back: "problem" } as const)[state] ?? "off";

export function useStateWord() {
  const t = useT();
  return (state: string): { tone: Tone; word: string } => ({
    previewed: { tone: "plain", word: t("Preview") },
    awaiting_approval: { tone: "warn", word: t("Awaiting approval") },
    scheduled: { tone: "info", word: t("Scheduled") },
    running: { tone: "info", word: t("Running") },
    verifying: { tone: "info", word: t("Verifying") },
    succeeded: { tone: "ok", word: t("Done") },
    failed: { tone: "bad", word: t("Failed") },
    rolled_back: { tone: "bad", word: t("Rolled back") },
    rejected: { tone: "plain", word: t("Rejected") },
    cancelled: { tone: "plain", word: t("Withdrawn") },
    pending: { tone: "plain", word: t("Waiting") },
    done: { tone: "ok", word: t("Done") },
  } as Record<string, { tone: Tone; word: string }>)[state] ?? { tone: "plain", word: state };
}
