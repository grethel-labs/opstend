import { useState } from "react";
import { api } from "../api";
import { useT } from "../lib";

type Judged = { host_id: string; checks?: { outcome: string }[] };

/** Something about a host is not read yet: read those hosts now instead of waiting. */
export function ReadAgain({ candidates, onRead }: { candidates: Judged[]; onRead: () => void }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const unknown = candidates.filter((c) => c.checks?.some((x) => x.outcome === "unknown"));
  if (unknown.length === 0) return null;
  const read = () => {
    setBusy(true);
    // The node that reads each machine does it within a few seconds.
    void Promise.allSettled(unknown.map((c) => api.post(`/api/hosts/${encodeURIComponent(c.host_id)}/read`, {})))
      .then(() => window.setTimeout(() => { setBusy(false); onRead(); }, 8000));
  };
  return <div className="item"><button type="button" className="btn" disabled={busy} onClick={read}>{busy ? t("Reading…") : t("Read these hosts again")}</button></div>;
}
