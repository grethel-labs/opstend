import { api, type Job } from "../api";
import { href, useCan, useData, useT } from "../lib";
import { Card, useJobFlow } from "./ui";

type Ha = { available: boolean; reason?: string; protected?: boolean; state?: string | null; ready?: boolean; checks?: { ok: boolean; text: string }[] };

/** High availability of one Proxmox guest: what is checked, and turning it on or off. */
export function HaCard({ guestId }: { guestId: string }) {
  const t = useT();
  const canAct = useCan("operator");
  const { data } = useData<Ha>(`/api/proxmox/guests/${encodeURIComponent(guestId)}/ha`, ["job", "tick"]);
  const flow = useJobFlow();
  if (!data) return null;
  const change = (enable: boolean) => flow.start(() => api.post<Job>(`/api/proxmox/guests/${encodeURIComponent(guestId)}/ha`, { enable }));
  return (
    <Card title={t("High availability")} action={data.available && canAct && (data.protected
      ? <button className="btn small" onClick={() => change(false)}>{t("Turn off")}</button>
      : <button className="btn small primary" disabled={!data.ready} onClick={() => change(true)} data-zorec="ha-enable">{t("Turn on")}</button>)}>
      <div className="stack small" data-testid="ha-card">
        {!data.available && <span className="muted">{data.reason} <a href={href("/infra/clusters")}>{t("Proxmox clusters")}</a></span>}
        {data.available && <b>{data.protected ? t("Protected: if its node fails, another node starts it.") : t("Not protected: it stays down when its node fails.")}</b>}
        {data.state && <span className="muted">{t("State: {state}", { state: data.state })}</span>}
        {data.checks && <ul className="checks single">{data.checks.map((c, i) => <li key={i}><span className={c.ok ? "ok-text" : "warn-text"}>{c.ok ? "✓" : "✗"}</span>{c.text}</li>)}</ul>}
      </div>
      {flow.dialog}
    </Card>
  );
}
