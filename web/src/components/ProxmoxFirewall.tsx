import { useState } from "react";
import { api, type Job } from "../api";
import { Card, useJobFlow } from "./ui";
import { useCan, useData, useT } from "../lib";
import { WhoKeepsAccess } from "./WhoKeepsAccess";

type Rule = { type?: string; action?: string; enable?: number; source?: string; dest?: string; proto?: string; dport?: string; macro?: string; comment?: string };
type Level = { kind: "cluster" | "node" | "guest"; name: string; label: string; enabled: boolean; policy_in: string; policy_out: string; nic: boolean; rules: Rule[] };
type View = { cluster: string; scopes: Level[]; aliases: Record<string, string>; ipsets: Record<string, string[]>; groups: string[]; gaps: string[] };

const keep = "";

function ruleText(r: Rule) {
  return [r.type, r.action, r.macro && `macro ${r.macro}`, r.proto, r.source && `from ${r.source}`, r.dest && `to ${r.dest}`, r.dport && `port ${r.dport}`].filter(Boolean).join(" ");
}

/** The firewall of one Proxmox system, level by level, and a form that prepares a change.
 * Nothing is written from here: every change is a job whose preview a person approves. */
export function ProxmoxFirewall({ cluster }: { cluster: string }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data, error } = useData<View>(`/api/proxmox/firewall/${encodeURIComponent(cluster)}`, ["tick", "job"]);
  const [chosen, setChosen] = useState("");
  const [enable, setEnable] = useState(keep);
  const [policyIn, setPolicyIn] = useState(keep);
  const [policyOut, setPolicyOut] = useState(keep);
  const [minutes, setMinutes] = useState("5");
  // What a first enabling asks for: before its preview, who keeps access.
  const [step, setStep] = useState<Record<string, unknown> | null>(null);
  const [rule, setRule] = useState({ type: "in", action: "ACCEPT", source: "", dest: "", proto: "", dport: "", comment: "" });
  if (error || !data) return null;
  const dc = data.scopes.find((s) => s.kind === "cluster");
  const current = data.scopes.find((s) => `${s.kind}:${s.name}` === chosen) ?? dc;
  if (!current) return null;
  const first = (current.kind === "cluster" || current.kind === "node") && enable === "1" && !current.enabled;

  function change(extra: Record<string, unknown> = {}) {
    const options: Record<string, string | number> = {};
    if (enable !== keep) options.enable = Number(enable);
    if (policyIn !== keep) options.policy_in = policyIn;
    if (policyOut !== keep) options.policy_out = policyOut;
    const body: Record<string, unknown> = { scope: current!.kind, name: current!.name, options, ...extra };
    if (first) body.deadline = Math.max(1, Number(minutes) || 5) * 60;
    return body;
  }
  const prepare = (body: Record<string, unknown>) => flow.start(() => api.post<Job>(`/api/proxmox/firewall/${encodeURIComponent(cluster)}/jobs`, body));
  const list = `pve-access-${cluster}`;
  const forFirst = (body: Record<string, unknown>) => (first ? setStep(body) : void prepare(body));
  function addRule() {
    const r: Record<string, string> = { type: rule.type, action: rule.action };
    for (const k of ["source", "dest", "proto", "dport", "comment"] as const) if (rule[k]) r[k] = rule[k];
    forFirst(change({ add_rules: [r] }));
  }
  const nothing = enable === keep && policyIn === keep && policyOut === keep;

  return (
    <>
    <Card title={t("Firewall")} sub={t("What OpsTend reads from Proxmox. Every change is a preview that you approve first.")}>
      {data.gaps.length > 0 && <div className="banner warn small">{t("Parts that could not be read: {parts}", { parts: data.gaps.join(", ") })}</div>}
      {dc && !dc.enabled && (
        <div className="banner warn small row between" data-testid="firewall-off">
          <span>{t("The datacenter firewall is off, so no rule of any level is applied.")}</span>
          {canAct && <button className="btn small primary" disabled={flow.busy} onClick={() => setStep({ scope: "cluster", name: "", options: { enable: 1 } })}>{t("Turn on safely")}</button>}
        </div>
      )}
      <div className="table-wrap" tabIndex={0}>
        <table>
          <thead><tr><th>{t("Level")}</th><th>{t("State")}</th><th>{t("Policy in / out")}</th><th>{t("Rules")}</th></tr></thead>
          <tbody>
            {data.scopes.map((s) => (
              <tr key={`${s.kind}:${s.name}`}>
                <td><b>{s.kind === "cluster" ? t("Datacenter") : s.label}</b>{s.kind === "node" && <span className="sub">{t("Node")}</span>}</td>
                <td>{s.enabled ? <span className="pill ok plain">{t("on")}</span> : <span className="pill plain">{t("off")}</span>}{s.kind === "guest" && s.enabled && !s.nic && <span className="sub">{t("no network card uses it")}</span>}</td>
                <td className="mono">{s.policy_in} / {s.policy_out}</td>
                <td>{s.rules.length}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {canAct && (
        <div style={{ marginTop: 12 }}>
          <b className="small">{t("Change a level")}</b>
          <div className="row" style={{ marginTop: 6 }}>
            <select className="field" aria-label={t("Level")} value={`${current.kind}:${current.name}`} onChange={(e) => setChosen(e.target.value)}>
              {data.scopes.map((s) => <option key={`${s.kind}:${s.name}`} value={`${s.kind}:${s.name}`}>{s.kind === "cluster" ? t("Datacenter") : s.label}</option>)}
            </select>
            <select className="field" aria-label={t("Firewall")} value={enable} onChange={(e) => setEnable(e.target.value)}>
              <option value={keep}>{t("Leave on or off as it is")}</option><option value="1">{t("Turn on")}</option><option value="0">{t("Turn off")}</option>
            </select>
            {current.kind !== "node" && (
              <>
                <select className="field" aria-label={t("Incoming")} value={policyIn} onChange={(e) => setPolicyIn(e.target.value)}>
                  <option value={keep}>{t("Incoming: leave")}</option><option>ACCEPT</option><option>DROP</option><option>REJECT</option>
                </select>
                <select className="field" aria-label={t("Outgoing")} value={policyOut} onChange={(e) => setPolicyOut(e.target.value)}>
                  <option value={keep}>{t("Outgoing: leave")}</option><option>ACCEPT</option><option>DROP</option><option>REJECT</option>
                </select>
              </>
            )}
            {first && <label className="small">{t("Minutes to confirm")} <input className="field" style={{ width: 70 }} type="number" min={1} max={60} value={minutes} onChange={(e) => setMinutes(e.target.value)} /></label>}
            <button className="btn" disabled={nothing || flow.busy} onClick={() => forFirst(change())}>{t("Preview")}</button>
          </div>
          {first && <p className="small muted">{t("The first time, OpsTend keeps the web interface and its own ports open and the host turns the firewall off again by itself unless OpsTend confirms in time.")}</p>}
          <div className="row" style={{ marginTop: 8 }}>
            <select className="field" aria-label={t("Direction")} value={rule.type} onChange={(e) => setRule({ ...rule, type: e.target.value })}><option value="in">{t("incoming")}</option><option value="out">{t("outgoing")}</option></select>
            <select className="field" aria-label={t("Action")} value={rule.action} onChange={(e) => setRule({ ...rule, action: e.target.value })}><option>ACCEPT</option><option>DROP</option><option>REJECT</option></select>
            <input className="field" aria-label={t("From")} placeholder={t("From (address or network)")} value={rule.source} onChange={(e) => setRule({ ...rule, source: e.target.value })} />
            <input className="field" aria-label={t("To")} placeholder={t("To (address or network)")} value={rule.dest} onChange={(e) => setRule({ ...rule, dest: e.target.value })} />
            <select className="field" aria-label={t("Protocol")} value={rule.proto} onChange={(e) => setRule({ ...rule, proto: e.target.value })}><option value="">{t("any protocol")}</option><option>tcp</option><option>udp</option><option>icmp</option></select>
            <input className="field" aria-label={t("Port")} placeholder={t("Port")} value={rule.dport} onChange={(e) => setRule({ ...rule, dport: e.target.value })} />
            <input className="field" aria-label={t("Comment")} placeholder={t("Comment")} value={rule.comment} onChange={(e) => setRule({ ...rule, comment: e.target.value })} />
            <button className="btn" disabled={flow.busy} onClick={addRule}>{t("Add the rule")}</button>
          </div>
          {current.rules.length > 0 && <ol className="small" style={{ marginTop: 8 }}>{current.rules.map((r, i) => <li key={i} className="mono">{ruleText(r)}{r.comment ? `  # ${r.comment}` : ""}{r.enable === 0 ? ` (${t("off")})` : ""}</li>)}</ol>}
        </div>
      )}
      {flow.dialog}
    </Card>
    {canAct && step && (
      <WhoKeepsAccess key={JSON.stringify(step)} id={`${list}-first`} cluster={cluster} change={step} node={step.scope === "node"} busy={flow.busy} onCancel={() => setStep(null)}
        onDatacenter={() => document.querySelector(`[data-el="${CSS.escape(list)}"]`)?.scrollIntoView({ block: "start" })}
        onPrepare={(draft) => prepare({ ...step, ...draft })} />
    )}
    {canAct && dc?.enabled && <WhoKeepsAccess id={list} cluster={cluster} version={JSON.stringify(data.ipsets["opstend-management"] ?? [])} busy={flow.busy} onPrepare={(draft) => prepare({ scope: "cluster", ...draft })} />}
    </>
  );
}
