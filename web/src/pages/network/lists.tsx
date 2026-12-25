// Devices with their ports, and the clients behind them.
import { api, type Job } from "../../api";
import { HealthPill } from "../../components/Pill";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Link, Section, Table } from "../../elements";
import { useCan, useT } from "../../lib";
import { useSources } from "../NetworkSources";
import { canDo, sourceNames, type NetworkData } from "./types";

export function Devices({ data }: { data: NetworkData }) {
  const t = useT();
  const { data: sources } = useSources();
  const kind = { gateway: "Gateway", switch: "Switch", ap: t("Access point"), other: t("Device") };
  return (
    <Section id="network/devices" name={t("Devices and ports")} title="" flush>
      <Table id="network/devices/list" name={t("Devices and ports")} items={data.devices} idOf={(d) => d.id} nameOf={(d) => d.name}
        empty={<><span>{t("No network devices are known yet.")}</span> <Link id="network/devices/list/add-source" name={t("Add a network source")} to="/network/sources" /></>} columns={[
        { key: "name", name: t("Device"), cell: (d) => <><Link id={`network/devices/list/${d.id}/open`} name={d.name} to={`/devices/${encodeURIComponent(d.id)}`} /><span className="sub">{d.model}</span></> },
        { key: "kind", name: t("Kind"), cell: (d) => kind[d.kind] },
        { key: "address", name: t("Address"), cell: (d) => <span className="mono">{d.address}</span> },
        { key: "ports", name: t("Ports up"), numbers: true, cell: (d) => `${d.ports.filter((p) => p.up).length} / ${d.ports.length}` },
        { key: "firmware", name: "Firmware", cell: (d) => <>{d.firmware}{d.upgrade_to && <span className="sub">→ {d.upgrade_to}</span>}</> },
        { key: "source", name: t("Source"), cell: (d) => <span className="small">{sourceNames(sources, d.sources)}</span> },
        { key: "state", name: t("State"), cell: (d) => <HealthPill health={d.health} /> },
      ]} />
    </Section>
  );
}

export function Clients({ data }: { data: NetworkData }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data: sources } = useSources();
  const devices = Object.fromEntries(data.devices.map((d) => [d.mac, d.name]));
  const owner = Object.fromEntries(data.devices.map((d) => [d.mac, d.sources ?? []]));
  return (
    <Section id="network/clients" name="Clients" title="" flush>
      <Table id="network/clients/list" name="Clients" items={data.clients.filter((c) => c.name)} idOf={(c) => c.mac} nameOf={(c) => c.name!} columns={[
        { key: "name", name: "Client", cell: (c) => <><b>{c.name}</b><span className="sub mono">{c.mac}</span></> },
        { key: "address", name: t("Address"), cell: (c) => <span className="mono">{c.ip ?? "–"}</span> },
        { key: "vlan", name: "VLAN", numbers: true, cell: (c) => c.vlan ?? 1 },
        { key: "via", name: t("Connected via"), cell: (c) => <>{devices[c.device_mac ?? ""] ?? "–"}{c.wired && c.port ? ` · ${t("Port {port}", { port: c.port })}` : c.wired ? "" : ` · ${t("Wi-Fi")}`}</> },
        { key: "signal", name: t("Signal"), numbers: true, cell: (c) => (c.signal_dbm != null ? <span className={c.signal_dbm <= -75 ? "pill warn" : ""}>{c.signal_dbm} dBm</span> : "–") },
        {
          key: "do", name: t("Actions"), cell: (c) => canAct && canDo(sources, [...(c.sources ?? []), ...(owner[c.device_mac ?? ""] ?? [])], "client_block") && (
            <Button id={`network/clients/list/${c.mac}/block`} name={t("Block {c_name}", { c_name: c.name })} small effect="change" call="POST /api/jobs"
              onPress={() => flow.start(() => api.post<Job>("/api/jobs", { title: t("Block {c_name}", { c_name: c.name }), target: `client:${c.mac}`, steps: [{ action: "network.client_block", params: { mac: c.mac, block: true } }] }))}>
              {t("Block")}
            </Button>
          ),
        },
      ]} />
      {flow.dialog}
    </Section>
  );
}
