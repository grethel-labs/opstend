import { useState } from "react";
import { api } from "../api";
import { Button } from "../elements";
import { useLang, useT } from "../lib";

export type CancelledReview = { review: string; version: string };

/** A version whose review was cancelled stays without one: says so and starts it again. */
export function ReviewAgain({ workload, cancelled, canAct, onStarted }: { workload: string; cancelled: CancelledReview; canAct: boolean; onStarted: () => void }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [later, setLater] = useState<string | null>(null);
  const lang = useLang();
  const start = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const made = await api.post<{ job: string; waits_until?: string | null }>(`/api/workloads/${encodeURIComponent(workload)}/reviews?review=${encodeURIComponent(cancelled.review)}`, {});
      setLater(made.waits_until ?? null);
      onStarted();
      return { ok: true as const, job: made.job };
    } catch (e) {
      const reason = String((e as Error).message);
      setProblem(reason);
      return { ok: false as const, reason };
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="stack small" data-testid="review-cancelled">
      <p>{t("The review of version {version} was cancelled. Zorec does not review it again by itself.", { version: cancelled.version })}</p>
      {later && <div className="banner small" data-testid="review-later">{t("The review is already planned and starts on {when}. You can start it earlier under Jobs and log.", { when: new Date(later).toLocaleString(lang) })}</div>}
      {problem && <div className="banner warn small">{problem}</div>}
      {canAct && <div><Button id={`review-again/${cancelled.review}`} name={t("Review again")} action="review" effect="change" call="POST /api/workloads/{}/reviews" small busy={busy} onPress={start} /></div>}
    </div>
  );
}
