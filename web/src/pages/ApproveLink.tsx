import { useEffect, useState } from "react";
import { api } from "../api";
import { Button, Link, List, Section, Text, type ActionResult } from "../elements";
import { useT } from "../lib";
import { Stations } from "../look/drawings";
import "./jobs.css";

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

  async function decide(decision: "approve" | "reject"): Promise<ActionResult> {
    setBusy(true);
    try {
      await api.post(`/api/approval-links/${encodeURIComponent(token)}`, { decision });
      setDone(decision === "approve" ? t("Approved. OpsTend carries it out now.") : t("Rejected. Nothing changes."));
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setProblem(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login approve" data-testid="approve-link">
      <h1>{t("A change waits for you")}</h1>
      {problem && <div className="banner warn">{problem}</div>}
      {!shown && !problem && <p className="muted">{t("Loading…")}</p>}
      {shown && !done && (
        <Section id="change" name={shown.job.title} data-waits="">
          <Stations done={1} total={4} label={t("Way of the job")} />
          {shown.job.reason && <Text id="change/reason" name={t("Reason")}>{shown.job.reason}</Text>}
          <List id="change/steps" name={t("Steps")} items={shown.job.steps.map((step, place) => ({ step, place }))} idOf={(s) => String(s.place + 1)} nameOf={(s) => s.step.title || s.step.effect}>
            {({ step: s }) => <div className="small">{s.title}{s.effect && s.effect !== s.title && <span className="muted"> – {s.effect}</span>}</div>}
          </List>
          {!shown.waiting ? (
            <div className="banner">{t("This change no longer waits for a decision.")}</div>
          ) : shown.changed ? (
            <div className="banner warn">{t("The facts changed since the message was sent. Open OpsTend to decide.")}</div>
          ) : (
            <>
              <Text id="change/until" name={t("A change waits for you")} quiet>
                {t("You decide as {name}. This link works once, until {time}.", { name: shown.as, time: new Date(shown.expires * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) })}
              </Text>
              <div className="row wrap">
                <Button id="change/approve" name={t("Approve")} look="primary" effect="change" by="person" call="POST /api/approval-links/{}" busy={busy} onPress={() => decide("approve")} />
                <Button id="change/reject" name={t("Reject")} effect="change" by="person" call="POST /api/approval-links/{}" busy={busy} onPress={() => decide("reject")} />
              </div>
            </>
          )}
        </Section>
      )}
      {done && <div className="banner ok">{done}</div>}
      <Link id="open" name={t("Open OpsTend")} to={`/jobs/${shown?.job.id ?? ""}`} />
    </main>
  );
}
