import { api } from "../api";
import { go } from "../lib";

/** Discard a draft. Where a failed installation left an unfinished virtual machine, the server
 * answers with a job that deletes it too, and its page is opened for the person to approve. */
export async function discardDraft(workload: string): Promise<boolean> {
  const answer = await api.post<{ job?: string }>(`/api/workloads/${encodeURIComponent(workload)}/discard`);
  if (answer.job) go(`/jobs/${answer.job}`);
  return !!answer.job;
}
