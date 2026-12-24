// What an application may reach, and its paths to other applications: a draft, put forward by
// whoever uses it (the installation, or "Change" on the application's page).
import { useState } from "react";
import { Button, Choice, Field, List, Section, Switch } from "../elements";
import { useData, useT } from "../lib";
import type { Connection, Network, Workload } from "./workload";
import "./shop.css";

export function NetworkEditor({ id, network, setNetwork, connections, setConnections, self }: {
  id: string; network: Network; setNetwork: (n: Network) => void; connections: Connection[]; setConnections: (c: Connection[]) => void; self: string;
}) {
  const t = useT();
  const { data: workloads } = useData<Workload[]>("/api/workloads", []);
  // What is typed, blank lines and all, is shown while it names the network's hosts; else the
  // network's own list is. No effect copies one into the other: it would run after the draw and
  // take back what was typed in between.
  const [typed, setTyped] = useState("");
  const hostsIn = (text: string) => text.split(/\s+/).filter(Boolean);
  const listed = network.egress_hosts.join("\n");
  const hostText = hostsIn(typed).join("\n") === listed ? typed : listed;
  const targets = (workloads ?? []).filter((w) => w.id !== self && w.environment === "production");
  return (
    <div className="grid cols-2">
      <Section id={`${id}/outbound`} name={t("Outbound")} sub={t("What the application may reach on the internet.")}>
        <div className="stack">
          <Choice id={`${id}/egress`} name={t("Outbound")} labelHidden look="list" field="egress" value={network.egress} onChange={(v) => setNetwork({ ...network, egress: v as Network["egress"] })}
            options={[
              { value: "none", name: t("Nothing"), help: t("Safest. Updates come through OpsTend.") },
              { value: "allowlist", name: t("Only selected hosts"), help: t("Through a proxy that allows exactly these names.") },
              { value: "internet", name: t("The whole internet"), help: t("Needed by monitors and some integrations.") },
            ]} />
          {network.egress === "allowlist" && (
            <Field id={`${id}/hosts`} name={t("Allowed hosts, one per line")} field="egress-hosts" lines={4} value={hostText}
              onChange={(text) => { setTyped(text); setNetwork({ ...network, egress_hosts: hostsIn(text) }); }} />
          )}
          {network.egress === "internet" && (
            <Switch id={`${id}/lan`} name={t("May reach devices in your local network")} field="lan-access" on={network.lan === true} onChange={(lan) => setNetwork({ ...network, lan })}>
              <span><b>{t("May reach devices in your local network")}</b><span className="small muted">{t("Only for applications that need it, such as monitoring or home automation. If it is taken over, it can reach your devices. This host stays closed either way.")}</span></span>
            </Switch>
          )}
        </div>
      </Section>
      <Section id={`${id}/paths`} name={t("Paths to other applications")} sub={t("Without a path, applications cannot see each other.")}>
        <div className="stack">
          <List id={`${id}/paths/list`} name={t("Paths to other applications")} items={connections} idOf={(c) => `${c.to_workload}-${c.to_service}-${c.port}`} nameOf={(c) => `${c.to_workload}/${c.to_service}:${c.port}`}>
            {(c) => (
              <div className="row between small">
                <span><b>{c.to_workload}/{c.to_service}</b> : {c.port} — {c.reason || "–"}</span>
                <Button id={`${id}/paths/list/${c.to_workload}-${c.to_service}-${c.port}/remove`} name={t("Remove")} small look="quiet" effect="draft" onPress={async () => { setConnections(connections.filter((x) => x !== c)); return { ok: true }; }} />
              </div>
            )}
          </List>
          {targets.length === 0 ? <span className="muted small">{t("No other applications to connect to.")}</span>
            : <AddConnection id={`${id}/paths`} targets={targets} onAdd={(c) => setConnections([...connections.filter((x) => x.to_workload !== c.to_workload || x.to_service !== c.to_service || x.port !== c.port), c])} />}
        </div>
      </Section>
    </div>
  );
}

function AddConnection({ id, targets, onAdd }: { id: string; targets: Workload[]; onAdd: (c: Connection) => void }) {
  const t = useT();
  const [to, setTo] = useState(targets[0]?.id ?? "");
  const [choice, setChoice] = useState("");
  const [reason, setReason] = useState("");
  const ports = (targets.find((w) => w.id === to)?.services ?? []).flatMap((s) => s.ports.map((p) => ({ service: s.name, port: p.container })));
  const chosen = ports.find((p) => `${p.service}:${p.port}` === choice) ?? ports[0];
  return (
    <div className="stack">
      <div className="app-fields">
        <Choice id={`${id}/to`} name={t("Application")} value={to} onChange={(v) => { setTo(v); setChoice(""); }} options={targets.map((w) => ({ value: w.id, name: w.name }))} />
        <Choice id={`${id}/port`} name={t("Port")} value={chosen ? `${chosen.service}:${chosen.port}` : ""} onChange={setChoice} options={ports.map((p) => ({ value: `${p.service}:${p.port}`, name: `${p.service}:${p.port}` }))} />
      </div>
      <Field id={`${id}/reason`} name={t("Why, e.g. sends measurements")} value={reason} onChange={setReason} />
      <div className="row"><Button id={`${id}/add`} name={t("Add path")} icon="plus" small effect="draft" disabled={!chosen && t("The chosen application has no port.")}
        onPress={async () => { if (chosen) onAdd({ to_workload: to, to_service: chosen.service, port: chosen.port, reason }); return { ok: true }; }} /></div>
    </div>
  );
}
