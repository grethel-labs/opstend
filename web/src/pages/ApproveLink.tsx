import { useEffect, useState } from "react";
import { api } from "../api";
import { useT } from "../lib";

type Shown = {
  job: { id: string; title: string; reason: string; steps: { title: string; effect: string }[] };
  as: string;
  expires: number;
  waiting: boolean;
  changed: boolean;
};

/** Opened from a notification: shows one change and decides it, once, without signing in. */
export function ApproveLink({ token }: { token: string }) {
  const t = useT();
  const [shown, setShown] = useState<Shown | null>(null);
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api.get<Shown>(`/api/approval-links/${encodeURIComponent(token)}`).then(setShown).catch((e) => setProblem(String((e as Error).message)));
  }, [token]);

  async function decide(decision: "approve" | "reject") {
    setBusy(true);
    try {
      await api.post(`/api/approval-links/${encodeURIComponent(token)}`, { decision });
      setDone(decision === "approve" ? t("Approved. OpsTend carries it out now.") : t("Rejected. Nothing changes."));
    } catch (e) {
      setProblem(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login" data-testid="approve-link">
      <div className="card stack" style={{ maxWidth: 520, margin: "10vh auto", padding: 24 }}>
        <h1 style={{ margin: 0 }}>{t("A change waits for you")}</h1>
        {problem && <div className="banner warn">{problem}</div>}
        {!shown && !problem && <p className="muted">{t("Loading…")}</p>}
        {shown && !done && (
          <>
            <h2 style={{ margin: 0 }}>{shown.job.title}</h2>
            {shown.job.reason && <p>{shown.job.reason}</p>}
            <ul className="small">{shown.job.steps.map((s, i) => <li key={i}>{s.title}{s.effect && <span className="muted"> – {s.effect}</span>}</li>)}</ul>
            {!shown.waiting ? (
              <div className="banner">{t("This change no longer waits for a decision.")}</div>
            ) : shown.changed ? (
              <div className="banner warn">{t("The facts changed since the message was sent. Open OpsTend to decide.")}</div>
            ) : (
              <>
                <p className="small muted">{t("You decide as {name}. This link works once, until {time}.", { name: shown.as, time: new Date(shown.expires * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) })}</p>
                <div className="row">
                  <button className="btn primary" disabled={busy} onClick={() => decide("approve")}>{t("Approve")}</button>
                  <button className="btn" disabled={busy} onClick={() => decide("reject")}>{t("Reject")}</button>
                </div>
              </>
            )}
          </>
        )}
        {done && <div className="banner ok">{done}</div>}
        <a className="small" href={`#/jobs/${shown?.job.id ?? ""}`}>{t("Open OpsTend")}</a>
      </div>
    </main>
  );
}
