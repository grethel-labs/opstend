import { useState } from "react";
import { api, type Job } from "../api";
import { Button, Choice, Field, List, Section, State, Table, Text, type ActionResult } from "../elements";
import { useJobFlow } from "./jobFlow";
import { useCan, useData, useT } from "../lib";
import { waitsAt } from "./firewallWaits";
import { WhoKeepsAccess } from "./WhoKeepsAccess";

type Rule = { type?: string; action?: string; enable?: number; source?: string; dest?: string; proto?: string; dport?: string; macro?: string; comment?: string };
type Level = { kind: "cluster" | "node" | "guest"; name: string; label: string; enabled: boolean; policy_in: string; policy_out: string; nic: boolean; rules: Rule[] };
type View = { cluster: string; scopes: Level[]; aliases: Record<string, string>; ipsets: Record<string, string[]>; groups: string[]; gaps: string[]; };

const keep = "";

function ruleText(r: Rule) {
  return [r.type, r.action, r.macro && `macro ${r.macro}`, r.proto, r.source && `from ${r.source}`, r.dest && `to ${r.dest}`, r.dport && `port ${r.dport}`].filter(Boolean).join(" ");
}

/** The firewall of one Proxmox system, level by level, and a form that prepares a change.
 * Nothing is written from here: every change is a job whose preview a person approves. */
export function ProxmoxFirewall({ cluster, name }: { cluster: string; name: string }) {
  const t = useT();
  const canAct = useCan("operator");
  // A job that waits for the person leads to where they say that they get in.
  const flow = useJobFlow((job) => {
    const here = waitsAt(job);
    if (here) { setStep(null); setEnable(keep); }
    return here ?? `/jobs/${job.id}`;
  });
  const { data, error } = useData<View>(`/api/proxmox/firewall/${encodeURIComponent(cluster)}`, ["tick", "job"]);
  const [chosen, setChosen] = useState("");
  const [enable, setEnable] = useState(keep);
  const [policyIn, setPolicyIn] = useState(keep);
  const [policyOut, setPolicyOut] = useState(keep);
  // What a first enabling asks for: before its preview, who keeps access.
  const [step, setStep] = useState<Record<string, unknown> | null>(null);
  const [adding, setAdding] = useState(false);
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
    return { scope: current!.kind, name: current!.name, options, ...extra } as Record<string, unknown>;
  }
  const prepare = (body: Record<string, unknown>) => flow.start(() => api.post<Job>(`/api/proxmox/firewall/${encodeURIComponent(cluster)}/jobs`, body));
  const list = `pve-access-${cluster}`;
  const id = `pve-firewall-${cluster}`;
  // A first enabling asks who keeps access before there is a preview to show.
  const forFirst = async (body: Record<string, unknown>): Promise<ActionResult> => {
    if (!first) return prepare(body);
    setStep(body);
    return { ok: true, waits: "confirmation" };
  };
  function addRule() {
    const r: Record<string, string> = { type: rule.type, action: rule.action };
    for (const k of ["source", "dest", "proto", "dport", "comment"] as const) if (rule[k]) r[k] = rule[k];
    return forFirst(change({ add_rules: [r] }));
  }
  const nothing = enable === keep && policyIn === keep && policyOut === keep;
  const levelName = (s: Level) => (s.kind === "cluster" ? t("Datacenter") : s.label);
  const levelId = (s: Level) => (s.kind === "cluster" ? "datacenter" : `${s.kind}-${s.name}`);
  const policies = (leave: string) => [{ value: keep, name: leave }, ...["ACCEPT", "DROP", "REJECT"].map((v) => ({ value: v, name: v }))];
  const call = "POST /api/proxmox/firewall/{}/jobs";
  const word = (field: keyof typeof rule) => (value: string) => setRule((r) => ({ ...r, [field]: value }));

  return (
    <>
    <Section id={id} name={t("Firewall of {name}", { name })} title={t("Firewall")} sub={t("What OpsTend reads from Proxmox. Every change is a preview that you approve first.")}>
      <div className="stack">
        {data.gaps.length > 0 && (
          <Text id={`${id}/gaps`} name={t("Not read")}><p className="field-why">{t("Parts that could not be read: {parts}", { parts: data.gaps.join(", ") })}</p></Text>
        )}
        {dc && !dc.enabled && (
          <div className="row between" data-testid="firewall-off">
            <Text id={`${id}/off`} name={t("State")}><State tone="warn">{t("off")}</State> {t("The datacenter firewall is off, so no rule of any level is applied.")}</Text>
            {canAct && <Button id={`${id}/turn-on`} name={t("Turn on safely")} look="primary" small effect="look" disabled={flow.busy && t("Loading …")} onPress={() => setStep({ scope: "cluster", name: "", options: { enable: 1 } })} />}
          </div>
        )}
        <Table<Level> id={`${id}/levels`} name={t("Where the firewall applies")} items={data.scopes} idOf={levelId} nameOf={levelName}
          columns={[
            { key: "level", name: t("Level"), cell: (s) => <><b>{levelName(s)}</b>{s.kind === "node" && <span className="sub">{t("Node")}</span>}</> },
            { key: "state", name: t("State"), cell: (s) => <><State tone={s.enabled ? "ok" : "plain"}>{s.enabled ? t("on") : t("off")}</State>{s.kind === "guest" && s.enabled && !s.nic && <span className="sub">{t("no network card uses it")}</span>}</> },
            { key: "policy", name: t("Policy in / out"), cell: (s) => <span className="mono">{s.policy_in} / {s.policy_out}</span> },
            { key: "rules", name: t("Rules"), numbers: true, cell: (s) => s.rules.length },
          ]} />
        {canAct && (
          <>
            <h3>{t("Change a level")}</h3>
            <div className="row" style={{ alignItems: "flex-end" }}>
              <Choice id={`${id}/level`} name={t("Level")} effect="look" value={`${current.kind}:${current.name}`} onChange={setChosen}
                options={data.scopes.map((s) => ({ value: `${s.kind}:${s.name}`, name: levelName(s) }))} />
              <Choice id={`${id}/enable`} name={t("Firewall")} value={enable} onChange={setEnable}
                options={[{ value: keep, name: t("Leave on or off as it is") }, { value: "1", name: t("Turn on") }, { value: "0", name: t("Turn off") }]} />
              {current.kind !== "node" && (
                <>
                  <Choice id={`${id}/incoming`} name={t("Incoming")} value={policyIn} onChange={setPolicyIn} options={policies(t("Incoming: leave"))} />
                  <Choice id={`${id}/outgoing`} name={t("Outgoing")} value={policyOut} onChange={setPolicyOut} options={policies(t("Outgoing: leave"))} />
                </>
              )}
              <Button id={`${id}/preview`} name={t("Preview")} effect="change" call={call} disabled={(nothing && t("Choose what changes first.")) || (flow.busy && t("Loading …"))} onPress={() => forFirst(change())} />
            </div>
            {first && <Text id={`${id}/first`} name={t("The first time")}><p className="small muted">{t("The first time, OpsTend keeps the web interface and its own ports open and the host turns the firewall off again by itself unless you or OpsTend confirm in time. Who confirms is chosen in the next step.")}</p></Text>}
            {/* numbered: of the rules of a firewall, the first that fits decides */}
            {current.rules.length > 0 && (
              <List id={`${id}/rules`} name={t("Rules of {name}", { name: levelName(current) })} items={current.rules.map((r, i) => ({ i, line: `${i + 1}. ${ruleText(r)}${r.comment ? `  # ${r.comment}` : ""}${r.enable === 0 ? ` (${t("off")})` : ""}` }))}
                idOf={(r) => String(r.i)} nameOf={(r) => r.line}>
                {(r) => <span className="mono">{r.line}</span>}
              </List>
            )}
            {/* what is folded away is not on the page: Zorec opens it first, and nobody adds a rule unseen */}
            {!adding ? (
              <div className="row"><Button id={`${id}/new-rule`} name={t("Add a rule")} effect="look" onPress={() => setAdding(true)} /></div>
            ) : (
              <div className="row" style={{ alignItems: "flex-end" }}>
                <Choice id={`${id}/rule/direction`} name={t("Direction")} value={rule.type} onChange={word("type")} options={[{ value: "in", name: t("incoming") }, { value: "out", name: t("outgoing") }]} />
                <Choice id={`${id}/rule/action`} name={t("Action")} value={rule.action} onChange={word("action")} options={["ACCEPT", "DROP", "REJECT"].map((v) => ({ value: v, name: v }))} />
                <Field id={`${id}/rule/from`} name={t("From")} share="value" placeholder={t("From (address or network)")} value={rule.source} onChange={word("source")} />
                <Field id={`${id}/rule/to`} name={t("To")} share="value" placeholder={t("To (address or network)")} value={rule.dest} onChange={word("dest")} />
                <Choice id={`${id}/rule/protocol`} name={t("Protocol")} value={rule.proto} onChange={word("proto")} options={[{ value: "", name: t("any protocol") }, ...["tcp", "udp", "icmp"].map((v) => ({ value: v, name: v }))]} />
                <Field id={`${id}/rule/port`} name={t("Port")} share="value" value={rule.dport} onChange={word("dport")} />
                <Field id={`${id}/rule/comment`} name={t("Comment")} value={rule.comment} onChange={word("comment")} />
                <Button id={`${id}/rule/close`} name={t("Close")} look="quiet" effect="look" onPress={() => setAdding(false)} />
                <Button id={`${id}/rule/add`} name={t("Add the rule")} effect="change" call={call} disabled={flow.busy && t("Loading …")} onPress={addRule} />
              </div>
            )}
          </>
        )}
      </div>
      {flow.dialog}
    </Section>
    {canAct && step && (
      <WhoKeepsAccess key={JSON.stringify(step)} id={`${list}-first`} cluster={cluster} change={step} node={step.scope === "node"} busy={flow.busy} onCancel={() => setStep(null)}
        onDatacenter={() => document.querySelector(`[data-el="${CSS.escape(list)}"]`)?.scrollIntoView({ block: "start" })}
        onPrepare={(draft) => prepare({ ...step, ...draft })} />
    )}
    {canAct && dc?.enabled && <WhoKeepsAccess id={list} cluster={cluster} version={JSON.stringify(data.ipsets["opstend-management"] ?? [])} busy={flow.busy} onPrepare={(draft) => prepare({ scope: "cluster", ...draft })} />}
    </>
  );
}
