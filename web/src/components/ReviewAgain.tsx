import { useState } from "react";
import { api } from "../api";
import { Button } from "../elements";
import { useT } from "../lib";

export type CancelledReview = { review: string; version: string };

/** A version whose review was cancelled stays without one: says so and starts it again. */
export function ReviewAgain({ workload, cancelled, canAct, onStarted }: { workload: string; cancelled: CancelledReview; canAct: boolean; onStarted: () => void }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const start = async () => {
    setBusy(true);
    setProblem(null);
    try {
      const made = await api.post<{ job: string }>(`/api/workloads/${encodeURIComponent(workload)}/reviews?review=${encodeURIComponent(cancelled.review)}`, {});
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
      {problem && <div className="banner warn small">{problem}</div>}
      {canAct && <div><Button id={`review-again/${cancelled.review}`} name={t("Review again")} action="review" effect="change" call="POST /api/workloads/{}/reviews" small busy={busy} onPress={start} /></div>}
    </div>
  );
}
