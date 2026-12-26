// The networks, the firewall rules in their order, the port forwards, and blocking between networks.
import { useState } from "react";
import { api, type Job } from "../../api";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Choice, Section, State, Table } from "../../elements";
import { useCan, useT } from "../../lib";
import { useSources } from "../NetworkSources";
import { sourceNames, type NetworkData } from "./types";

export function Vlans({ data }: { data: NetworkData }) {
  const t = useT();
  const flow = useJobFlow();
  const canAct = useCan("operator");
  const { data: sources } = useSources();
  const routed = data.networks.filter((n) => n.source === "linux-router");
  const forwards = data.forwards ?? [];
  const name = (id: string) => data.networks.find((n) => n.id === id)?.name ?? id.replace("net:", "");
  return (
    <>
      <div className="grid cols-2">
        <Section id="network/vlans" name={t("Networks")} flush>
          <Table id="network/vlans/list" name={t("Networks")} items={data.networks} idOf={(n) => n.id} nameOf={(n) => n.name} columns={[
            { key: "name", name: t("Network"), cell: (n) => <><b>{n.name}</b><span className="sub">{[n.purpose === "remote-access" ? t("Remote access (VPN)") : n.purpose, n.source_id ? sourceNames(sources, [n.source_id]) : n.source === "linux-router" ? t("Linux router") : ""].filter(Boolean).join(" · ")}</span></> },
            { key: "vlan", name: "VLAN", numbers: true, cell: (n) => (n.purpose === "remote-access" ? "–" : (n.vlan ?? 1)) },
            { key: "subnet", name: "Subnetz", cell: (n) => <span className="mono">{n.subnet}</span> },
            { key: "isolated", name: t("Isolated"), cell: (n) => (n.isolated ? <State tone="ok">{t("yes")}</State> : "–") },
          ]} />
        </Section>
        <Section id="network/firewall" name={t("Firewall rules")} sub={t("In evaluation order")} flush>
          <Table id="network/firewall/list" name={t("Firewall rules")} items={data.firewall} idOf={(r) => r.id} nameOf={(r) => r.name} columns={[
            { key: "order", name: "#", numbers: true, cell: (r) => r.order },
            { key: "rule", name: t("Rule"), cell: (r) => <><b>{r.name}</b>{r.ports && <span className="sub">{r.protocol} {r.ports}</span>}{r.source_id && <span className="sub">{sourceNames(sources, [r.source_id])}</span>}</> },
            { key: "way", name: t("From → To"), cell: (r) => `${name(r.src)} → ${name(r.dst)}` },
            {
              key: "effect", name: t("Effect"), cell: (r) => (
                <>
                  <State tone={r.action === "allow" ? "ok" : "bad"}>{r.action === "allow" ? t("allow") : t("drop")}</State>
                  {r.source === "linux-router" && canAct && <Button id={`network/firewall/list/${r.id}/allow`} name={t("Allow again")} small effect="change" call="POST /api/network/blocks/remove"
                    onPress={() => flow.start(() => api.post<Job>("/api/network/blocks/remove", { rule: r.id }))} />}
                </>
              ),
            },
          ]} />
        </Section>
      </div>
      {forwards.length > 0 && (
        <Section id="network/forwards" name={t("Port forwards")} sub={t("What is reachable from outside, as the firewall or router reports it")} flush>
          <Table id="network/forwards/list" name={t("Port forwards")} items={forwards} idOf={(f) => f.id} nameOf={(f) => f.name || f.external_port} columns={[
            { key: "name", name: t("Name"), cell: (f) => <b data-testid="forward">{f.name || "–"}</b> },
            { key: "outside", name: t("Outside"), cell: (f) => <span className="mono">{f.protocol} {f.external_port}{f.interface ? ` (${f.interface})` : ""}</span> },
            { key: "to", name: t("Goes to"), cell: (f) => <span className="mono">{f.target}{f.target_port ? `:${f.target_port}` : ""}</span> },
            { key: "source", name: t("Source"), cell: (f) => <span className="small">{sourceNames(sources, [f.source_id])}</span> },
            { key: "state", name: t("State"), cell: (f) => <State tone={f.enabled ? "ok" : "plain"}>{f.enabled ? t("on") : t("off")}</State> },
          ]} />
        </Section>
      )}
      {routed.length > 1 && canAct && <Blocks routed={routed} start={flow.start} />}
      {flow.dialog}
    </>
  );
}

function Blocks({ routed, start }: { routed: NetworkData["networks"]; start: ReturnType<typeof useJobFlow>["start"] }) {
  const t = useT();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const source = from || routed[0].id;
  const target = to || routed[1].id;
  const options = routed.map((n) => ({ value: n.id, name: `${n.name} (${n.subnet})` }));
  const prepare = () => start(() => api.post<Job>("/api/network/blocks", { source, target }));
  return (
    <Section id="network/blocks" name={t("Block traffic between networks")} sub={t("On a Linux router OpsTend manages: a rule in OpsTend's own table, set as a job that can be rolled back.")}>
      <form className="row network-line" onSubmit={(e) => { e.preventDefault(); void prepare(); }}>
        <Choice id="network/blocks/from" name={t("From")} field="block-from" value={source} onChange={setFrom} options={options} />
        <Choice id="network/blocks/to" name={t("To")} field="block-to" value={target} onChange={setTo} options={options} />
        <Button id="network/blocks/prepare" name={t("Prepare")} effect="change" call="POST /api/network/blocks" submit onPress={prepare} />
      </form>
    </Section>
  );
}
