// What of one program waits for a person: an approval, a new version, a takeover, or a start that
// did not happen. Pure, so the page, the chip with its count and the tests say the same.
import type { Instance, Program } from "./types";

/** A job that ended without starting anything. */
const DID_NOT_HAPPEN = ["failed", "rejected", "rolled_back", "cancelled"];

export type Need =
  | { kind: "approval" | "not-started"; instance: Instance; job: { id: string; state: string; title: string } }
  | { kind: "takeover"; instance: Instance; version: string }
  | { kind: "version"; version: string; status: "waits" | "tested" };

export function needs(p: Program): Need[] {
  const found: Need[] = [];
  for (const instance of p.instances) {
    const job = instance.job;
    if (job?.state === "awaiting_approval") found.push({ kind: "approval", instance, job });
    else if (job && instance.state === "draft" && DID_NOT_HAPPEN.includes(job.state)) found.push({ kind: "not-started", instance, job });
    if (instance.update?.state === "waits") found.push({ kind: "takeover", instance, version: instance.update.version });
  }
  const w = p.waiting;
  if (w && (w.status === "waits" || w.status === "tested")) found.push({ kind: "version", version: w.version, status: w.status });
  return found;
}
