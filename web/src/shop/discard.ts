import { api } from "../api";
import { go } from "../lib";
import type { Told } from "./Confirm";

/** Discard a draft. Where a failed installation left an unfinished virtual machine, the server
 * answers with a job that deletes it too, and its page is opened for the person to approve.
 * Otherwise `done` runs: at once, or after what the server still had to say was read. */
export async function discardDraft(workload: string, done: () => void): Promise<Told | void> {
  const answer = await api.post<{ job?: string; note?: string }>(`/api/workloads/${encodeURIComponent(workload)}/discard`);
  if (answer.job) go(`/jobs/${answer.job}`);
  else if (answer.note) return { note: answer.note, done };
  else done();
}
