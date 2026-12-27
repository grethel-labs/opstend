import { api, type Job } from "../api";
import { Button, Link, Section, Waits } from "../elements";
import { useCan, useData, useT } from "../lib";
import { useJobFlow } from "./jobFlow";

type Ha = { available: boolean; reason?: string; protected?: boolean; state?: string | null; ready?: boolean; checks?: { ok: boolean; text: string }[] };

/** High availability of one Proxmox guest: what is checked, and turning it on or off. */
export function HaCard({ guestId }: { guestId: string }) {
  const t = useT();
  const canAct = useCan("operator");
  const { data, waiting } = useData<Ha>(`/api/proxmox/guests/${encodeURIComponent(guestId)}/ha`, ["job", "tick"]);
  const flow = useJobFlow();
  if (!data) return <Waits on={waiting} />;
  const change = (enable: boolean) => flow.start(() => api.post<Job>(`/api/proxmox/guests/${encodeURIComponent(guestId)}/ha`, { enable }));
  return (
    <Section id="guest/ha" name={t("High availability")} action={data.available && canAct && (data.protected
      ? <Button id="guest/ha/off" name={t("Turn off")} effect="change" call="POST /api/proxmox/guests/{}/ha" small onPress={() => change(false)} />
      : <Button id="guest/ha/on" name={t("Turn on")} effect="change" call="POST /api/proxmox/guests/{}/ha" small look="primary"
        disabled={!data.ready && t("Not everything it needs is met.")} onPress={() => change(true)} />)}>
      <div className="stack small" data-testid="ha-card">
        {!data.available && <span className="muted">{data.reason} <Link id="guest/ha/clusters" name={t("Proxmox clusters")} to="/infra/clusters" /></span>}
        {data.available && <b>{data.protected ? t("Protected: if its node fails, another node starts it.") : t("Not protected: it stays down when its node fails.")}</b>}
        {data.state && <span className="muted">{t("State: {state}", { state: data.state })}</span>}
        {data.checks && <ul className="checks single">{data.checks.map((c, i) => <li key={i}><span className={c.ok ? "ok-text" : "warn-text"}>{c.ok ? "✓" : "✗"}</span>{c.text}</li>)}</ul>}
      </div>
      {flow.dialog}
    </Section>
  );
}
