import { href, useT } from "../lib";
import type { Tone } from "../elements";
import type { Instance } from "./types";

/** One colour per state, the same on the tile, in the list and in the drawing. */
export function instanceTone(i: Instance): Tone {
  if (i.state === "draft") return i.job?.state === "failed" || i.job?.state === "rolled_back" ? "bad" : "info";
  if (i.state === "failed") return "bad";
  if (i.state === "stopped" || i.state === "expired") return "plain";
  return i.state === "running" ? "ok" : "info";
}

/**
 * What a tile or row says about an instance. A draft is only planned: nothing runs, so it never looks like a running
 * one. The job (if the node tells) says why: it waits for approval, it is on its way, or it did not happen.
 */
export function useInstanceState() {
  const t = useT();
  return (i: Instance): { label: string | null; notRunning: boolean; discardable: boolean; jobHref: string; jobLabel: string } => {
    const workloadHref = href(`/apps/${encodeURIComponent(i.workload)}`);
    if (i.state !== "draft") return { label: null, notRunning: false, discardable: false, jobHref: workloadHref, jobLabel: t("Open") };
    const job = i.job ?? null;
    const jobHref = job ? href(`/jobs/${encodeURIComponent(job.id)}`) : workloadHref;
    const jobLabel = job ? t("Open the job") : t("Open");
    const label = !job ? t("Not started")
      : job.state === "awaiting_approval" ? t("Waits for approval")
      : job.state === "rejected" ? t("Not started: declined")
      : job.state === "failed" ? t("Not started: failed")
      : job.state === "cancelled" ? t("Not started: cancelled")
      : job.state === "rolled_back" ? t("Not started: rolled back")
      : job.state === "running" || job.state === "verifying" ? t("Starting")
      : job.state === "scheduled" ? t("Planned")
      : t("Not started");
    // No job waits to start it: a person may clear it away (the server checks again).
    const discardable = !job || ["rejected", "failed", "cancelled", "rolled_back"].includes(job.state);
    return { label, notRunning: true, discardable, jobHref, jobLabel };
  };
}
