// The word for a state of a system, a job or a finding, in its colour. A page that wants Zorec to
// point at one uses State of elements/ with an id.
import type { ReactNode } from "react";
import type { Health } from "../api";
import { State, type Tone } from "../elements";
import { useT } from "../lib";

const TONE: Record<string, Tone> = {
  ok: "ok", running: "ok", succeeded: "ok", healthy: "ok", done: "ok", handling: "info",
  warning: "warn", medium: "warn", waiting: "warn", awaiting_approval: "warn", scheduled: "info", verifying: "info", paused: "warn", suspect: "warn",
  critical: "bad", high: "bad", failed: "bad", rolled_back: "bad", needs_operator: "bad", down: "bad", rejected: "plain",
  low: "info", stopped: "plain", unknown: "plain", maintenance: "info", previewed: "plain", cancelled: "plain",
};

export function Pill({ state, children }: { state: string; children?: ReactNode }) {
  const t = useT();
  const labels: Record<string, string> = {
    ok: t("Healthy"), warning: t("Warning"), critical: t("Failing"),
    unknown: t("Unknown"), maintenance: t("Maintenance"),
    running: t("Running"), stopped: t("Stopped"), paused: t("Paused"),
    awaiting_approval: t("Awaiting approval"), scheduled: t("Scheduled"),
    verifying: t("Verifying"), succeeded: t("Done"), failed: t("Failed"),
    rolled_back: t("Rolled back"), rejected: t("Rejected"), cancelled: t("Withdrawn"), previewed: t("Preview"),
    handling: t("Being fixed"), waiting: t("Waiting"), needs_operator: t("Needs you"),
    critical_sev: "", high: t("High"), medium: t("Medium"), low: t("Low"),
    healthy: t("Healthy"), suspect: t("Suspect"), down: t("Down"),
    joining: t("Joining"), draining: t("Draining"),
  };
  return <State tone={TONE[state] ?? "plain"}>{children ?? labels[state] ?? state}</State>;
}

export function HealthPill({ health }: { health: Health }) {
  return <Pill state={health} />;
}
