import type { Job } from "../api";

/** The element of the page that waits for a person after a first enabling. */
export const waitsId = (cluster: string) => `pve-waits-${cluster}`;

/** Where a person says that they get in, when the job waits for one; else null. */
export function waitsAt(job: Job): string | null {
  const step = job.steps.find((s) => s.action === "proxmox.firewall");
  if ((step?.params.change as { confirm?: string } | undefined)?.confirm !== "person") return null;
  return `/infra/clusters?el=${encodeURIComponent(`${waitsId(String(step!.params.cluster))}/confirm`)}`;
}
