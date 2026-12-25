// The settings of a page as the server describes them (`GET /api/settings/index`), and what a
// person changes on it. A change is a draft; one job puts them all forward, whose preview shows
// every value before and after, and nothing holds before a person approved it.
import { useEffect, useMemo, useState } from "react";
import { api, waitForApproval, type Job } from "../../api";
import { useHold, type ActionResult } from "../../elements";
import { useData, useLang, useT } from "../../lib";

export interface Entry {
  id: string;
  name: string;
  help: string;
  type: "text" | "number" | "yes-no" | "choice" | "list" | "secret";
  limits: { options?: { value: string | number | boolean | null; label: string }[]; format?: string; min?: number; max?: number; empty?: boolean; items?: string };
  by: "person" | null;
  value: unknown;
  set: boolean | null;
  hidden: boolean;
  page: string;
}

/** A value as the server takes it: a number is typed as text, and empty is none. */
const taken = (entry: Entry | undefined, value: unknown) => (entry?.type === "number" && typeof value === "string" ? (value.trim() === "" ? null : Number(value)) : value);
const same = (a: unknown, b: unknown) => JSON.stringify(a ?? "") === JSON.stringify(b ?? "");

export function useSettings() {
  const lang = useLang();
  const { data, error, reload } = useData<Entry[]>("/api/settings/index", ["job"]);
  useEffect(() => { reload(); }, [lang]); // the names come in the language of the reader
  // The page is not ready before the list is there, or known to be unreadable.
  useHold(data === null && error === null);
  const entries = useMemo(() => (data ? new Map(data.map((e) => [e.id, e])) : null), [data]);
  return { entries, error, reload };
}

export type Draft = ReturnType<typeof useDraft>;

export function useDraft(entries: Map<string, Entry>, reload: () => unknown) {
  const t = useT();
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  // What was saved, until the list has been loaded again: the old values do not flash up.
  const [saved, setSaved] = useState<Record<string, unknown>>({});
  useEffect(() => setSaved({}), [entries]);
  // Why the last save changed nothing: the job was not approved, or did not work.
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState(false);

  const holds = (id: string) => (id in saved ? saved[id] : entries.get(id)?.value);
  const value = (id: string) => (id in draft ? draft[id] : holds(id));
  const set = (id: string, next: unknown) => { setDone(false); setDraft((d) => ({ ...d, [id]: next })); };
  const changed = Object.keys(draft).filter((id) => !same(taken(entries.get(id), draft[id]), holds(id)));
  const typed = Object.keys(secrets).filter((id) => secrets[id] !== "");
  const discard = () => { setDraft({}); setSecrets({}); setProblem(""); };

  /** Sends the given values as one job. Answers as soon as the job is there; the rest
   * happens when a person has decided about it, then `after` runs. */
  async function send(changes: Record<string, unknown>, secretValues: Record<string, string> = {}, after?: () => unknown): Promise<ActionResult> {
    setProblem("");
    setDone(false);
    // What was sent is no draft any more; what was changed here meanwhile stays one.
    const without = <T,>(of: Record<string, T>, sent: Record<string, unknown>) => Object.fromEntries(Object.entries(of).filter(([id, v]) => !(id in sent) || !same(taken(entries.get(id), v), sent[id])));
    const finish = () => {
      setSaved((s) => ({ ...s, ...changes }));
      setDraft((d) => without(d, changes));
      setSecrets((s) => without(s, secretValues));
      setDone(true);
      reload();
    };
    const failed = (e: unknown) => {
      const reason = (e as Error).message;
      setProblem(reason);
      reload();
      return { ok: false as const, reason };
    };
    let job: Job | null;
    try {
      const answer = await api.post<Job | { job: Job | null }>("/api/settings/changes", { changes, secrets: secretValues });
      job = "job" in answer ? answer.job : answer;
    } catch (e) {
      return failed(e);
    }
    const run = async () => {
      if (job) await waitForApproval(job);
      finish();
      await after?.();
    };
    if (!job) {
      await run().catch(failed);
      return { ok: true };
    }
    void run().catch(failed);
    return { ok: true, job: job.id };
  }

  /** Everything that was changed here, as one job; `also` is sent along. */
  const save = (also: Record<string, unknown> = {}, after?: () => unknown): Promise<ActionResult> => {
    const changes = { ...also, ...Object.fromEntries(changed.map((id) => [id, taken(entries.get(id), draft[id])])) };
    const secretValues = Object.fromEntries(typed.map((id) => [id, secrets[id]]));
    if (!Object.keys(changes).length && !typed.length) return Promise.resolve({ ok: false, reason: t("Nothing would change.") });
    return send(changes, secretValues, after);
  };

  return {
    entries, value, holds, set, changed, discard, save, send, problem, setProblem, done,
    secrets, setSecret: (id: string, next: string | undefined) => setSecrets((s) => {
      const { [id]: _, ...rest } = s;
      return next === undefined ? rest : { ...rest, [id]: next };
    }),
    count: changed.length + typed.length,
    /** All that is typed here, for the band: what a job carries of it asks nothing on leaving. */
    typed: [draft, secrets],
  };
}
