import { useState } from "react";
import { api } from "../api";
import { Card } from "./ui";
import { useData, useLang, useT } from "../lib";

type Options = { policy: "ask" | "automatic" | "off"; keeps_data: boolean; warning: string; host_gone: boolean; backups: { id: string; created_at: string; tested: boolean }[]; hosts: { id: string; name: string }[]; others?: { id: string; name: string; reasons: string[] }[] };

/** When the application's host is gone: start it elsewhere from a backup. */
export function Recovery({ workload, canAct, onAction }: { workload: string; canAct: boolean; onAction: (action: string, extra?: Record<string, unknown>) => void }) {
  const t = useT();
  const lang = useLang();
  const { data, reload } = useData<Options>(`/api/workloads/${workload}/recovery`);
  const [backup, setBackup] = useState("");
  const [host, setHost] = useState("");
  if (!data) return null;
  const chosen = { backup: backup || data.backups[0]?.id, host: host || data.hosts[0]?.id };
  const policy = canAct && (
    <label className="row small">{t("If its host is gone")}
      <select name="recovery-policy" className="field" style={{ width: "auto" }} value={data.policy} onChange={(e) => api.put(`/api/workloads/${workload}/recovery-policy`, { recovery: e.target.value }).then(reload)}>
        <option value="ask">{t("Ask me to start it elsewhere")}</option>
        <option value="automatic">{t("Start it elsewhere by itself")}</option>
        <option value="off">{t("Wait for the host")}</option>
      </select></label>
  );
  if (!data.host_gone) return policy ? <div data-zorec="recovery">{policy}</div> : null;
  return (
    <Card title={t("Its host is gone")} sub={t("What changed after the chosen backup will be missing. If the old host returns, it stops its copy and keeps its data.")}>
      {data.warning && <div className="banner warn small">{data.warning}.</div>}
      {data.keeps_data && data.backups.length === 0 && <div className="banner warn small">{t("There is no usable backup on a healthy node")}</div>}
      {data.hosts.length === 0 && <div className="banner warn small">{t("No other host can take it. It starts again when its host is back.")}</div>}
      {(data.others ?? []).length > 0 && (
        <ul className="small muted reasons">{data.others?.map((o) => <li key={o.id}><b>{o.name}</b>: {o.reasons.join("; ")}</li>)}</ul>
      )}
      {canAct && (!data.keeps_data || data.backups.length > 0) && data.hosts.length > 0 && (
        <div className="row">
          {data.keeps_data && <label className="lbl">{t("Backup")}
            <select className="field" value={chosen.backup} onChange={(e) => setBackup(e.target.value)}>
              {data.backups.map((b) => <option key={b.id} value={b.id}>{new Date(b.created_at).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}{b.tested ? ` · ${t("Restore tested")}` : ""}</option>)}
            </select></label>}
          <label className="lbl">{t("New host")}
            <select className="field" value={chosen.host} onChange={(e) => setHost(e.target.value)}>
              {data.hosts.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
            </select></label>
          <button className="btn primary" onClick={() => onAction("recover", data.keeps_data ? chosen : { host: chosen.host })}>{t("Start it there")}</button>
        </div>
      )}
      {policy}
    </Card>
  );
}
