import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { Button, Choice, SaveBand, Section, Setting, type ActionResult, Waits } from "../elements";
import { useData, useLang, useT } from "../lib";
import { Flow } from "../look/drawings";

type Options = { policy: "ask" | "automatic" | "off"; keeps_data: boolean; warning: string; host_gone: boolean; backups: { id: string; created_at: string; tested: boolean }[]; hosts: { id: string; name: string }[]; others?: { id: string; name: string; reasons: string[] }[] };

/** When the application's host is gone: start it elsewhere from a backup. */
export function Recovery({ base, workload, name, hostName, canAct, onAction }: {
  base: string; workload: string; name: string; hostName: string | null; canAct: boolean; onAction: (action: string, extra?: Record<string, unknown>) => Promise<ActionResult>;
}) {
  const t = useT();
  const lang = useLang();
  const { data, reload, waiting } = useData<Options>(`/api/workloads/${workload}/recovery`);
  const [policy, setPolicy] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const [backup, setBackup] = useState("");
  const [host, setHost] = useState("");
  // The draft is what the person chose. What arrives settles one that says the same; any other
  // stays, also one chosen while a save was still under way.
  const held = useRef(data?.policy);
  held.current = data?.policy;
  useEffect(() => setPolicy((draft) => (draft === data?.policy ? null : draft)), [data?.policy]);
  if (!data) return <Waits on={waiting} />;
  const chosen = { backup: backup || data.backups[0]?.id, host: host || data.hosts[0]?.id };
  const changed = policy !== null && policy !== data.policy ? 1 : 0;
  async function save(): Promise<ActionResult> {
    const sent = policy;
    setProblem("");
    try {
      await api.put(`/api/workloads/${workload}/recovery-policy`, { recovery: sent });
      // The answer may come after the page already has the new rule.
      if (held.current === sent) setPolicy((draft) => (draft === sent ? null : draft));
      reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setProblem(reason);
      return { ok: false, reason };
    }
  }
  const setting = canAct && (
    <>
      <Setting id={`${base}/recovery/policy`} name={t("If its host is gone")} type="choice" field="recovery-policy" value={policy ?? data.policy} onChange={setPolicy}
        options={[{ value: "ask", name: t("Ask me to start it elsewhere") }, { value: "automatic", name: t("Start it elsewhere by itself") }, { value: "off", name: t("Wait for the host") }]} />
      <SaveBand id={`${base}/recovery/band`} changes={changed} values={policy} save={t("Save")} onSave={save} onDiscard={() => { setPolicy(null); setProblem(""); }}
        status={problem && changed > 0 ? <span className="banner warn small">{problem}</span> : undefined} />
    </>
  );
  if (!data.host_gone) return setting ? <div>{setting}</div> : null;
  const to = data.hosts.find((h) => h.id === chosen.host)?.name;
  return (
    <Section id={`${base}/recovery`} name={t("Its host is gone")} sub={t("What changed after the chosen backup will be missing. If the old host returns, it stops its copy and keeps its data.")}>
      {hostName && to && <Flow label={t("{name} moves from {from} to {to}.", { name, from: hostName, to })}
        stages={[{ things: [{ key: "from", name: hostName, note: t("gone") }] }, { by: name, things: [{ key: "to", name: to }] }]} />}
      {data.warning && <div className="banner warn small">{data.warning}.</div>}
      {data.keeps_data && data.backups.length === 0 && <div className="banner warn small">{t("There is no usable backup on a healthy node")}</div>}
      {data.hosts.length === 0 && <div className="banner warn small">{t("No other host can take it. It starts again when its host is back.")}</div>}
      {(data.others ?? []).length > 0 && (
        <ul className="small muted reasons">{data.others?.map((o) => <li key={o.id}><b>{o.name}</b>: {o.reasons.join("; ")}</li>)}</ul>
      )}
      {canAct && (!data.keeps_data || data.backups.length > 0) && data.hosts.length > 0 && (
        <div className="app-fields">
          {data.keeps_data && <Choice id={`${base}/recovery/backup`} name={t("Backup")} field="recovery-backup" value={chosen.backup} onChange={setBackup}
            options={data.backups.map((b) => ({ value: b.id, name: `${new Date(b.created_at).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}${b.tested ? ` · ${t("Restore tested")}` : ""}` }))} />}
          <Choice id={`${base}/recovery/host`} name={t("New host")} field="recovery-host" value={chosen.host} onChange={setHost} options={data.hosts.map((h) => ({ value: h.id, name: h.name }))} />
          <Button id={`${base}/recovery/start`} name={t("Start it there")} look="primary" effect="change" onPress={() => onAction("recover", data.keeps_data ? chosen : { host: chosen.host })} />
        </div>
      )}
      {setting}
    </Section>
  );
}
