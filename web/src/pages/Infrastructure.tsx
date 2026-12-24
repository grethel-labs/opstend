import { useState } from "react";
import { isProxmox, type Guest, type Host } from "../api";
import { updateProblem } from "../components/UpdateProblem";
import { Loading } from "../components/Loading";
import { Pill } from "../components/Pill";
import { Button, Fact, Facts, Link, List, Meter, Section, Table, Tabs, Text } from "../elements";
import { gb, pct, useCan, useData, useRoute, useT, useTn } from "../lib";
import { MachineBox } from "./systems/box";
import { byUrgency, guestKind, hostState, useStates } from "./systems/words";
import "./systems/systems.css";

/** Drawn at once; the others come at one press, so a large fleet stays quick. */
const BOXES = 24;

export function Infrastructure() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { params } = useRoute();
  const tab = params.get("tab") ?? "hosts";
  const site = params.get("site");
  const { data: hosts } = useData<Host[]>("/api/hosts");
  const { data: guests } = useData<Guest[]>("/api/guests");
  if (!hosts || !guests) return <Loading />;
  const shownHosts = hosts.filter((h) => !site || h.site === site).sort(byUrgency);
  const hostIds = new Set(shownHosts.map((h) => h.id));
  const shownGuests = guests.filter((g) => hostIds.has(g.host_id));

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow">{site ?? t("All sites")}</div>
          <h1>{t("Systems")}</h1>
          <Text id="systems/about" name={t("Systems")} quiet>{t("Proxmox, Linux servers and their VMs, LXC and containers – with the same actions on every platform.")}</Text>
        </div>
        <div className="row">
          {site && <Link id="systems/all-sites" name={t("Show all sites")} to="/infra" look="plain" />}
          {hosts.some(isProxmox) && <Link id="systems/clusters" name={t("Proxmox clusters")} to="/infra/clusters" look="plain" icon="cluster" />}
          {isAdmin && <Link id="systems/add" name={t("Add host")} to="/infra/add" look="primary" icon="plus" />}
        </div>
      </div>
      <Tabs id="systems/views" current={tab === "guests" ? "guests" : "hosts"} items={[
        { key: "hosts", path: "/infra", name: "Hosts", count: shownHosts.length },
        { key: "guests", path: "/infra?tab=guests", name: t("VMs and containers"), count: shownGuests.filter((g) => !g.template).length },
      ]} />
      {tab === "guests" ? <GuestTable id="systems/guests" guests={shownGuests} /> : <Hosts hosts={shownHosts} guests={shownGuests} />}
    </>
  );
}

function Hosts({ hosts, guests }: { hosts: Host[]; guests: Guest[] }) {
  const t = useT();
  const tn = useTn();
  const [all, setAll] = useState(false);
  const shown = all ? hosts : hosts.slice(0, BOXES);
  return (
    <>
      <List id="systems/hosts" name="Hosts" items={shown} idOf={(h) => h.id} nameOf={(h) => h.name} stateOf={hostState} empty={t("No hosts yet.")} data-testid="host-boxes">
        {(h) => <HostRow host={h} guests={guests.filter((g) => g.host_id === h.id)} />}
      </List>
      {shown.length < hosts.length && (
        <Button id="systems/hosts-all" name={tn("Show {count} more host", "Show {count} more hosts", hosts.length - shown.length)} effect="look" onPress={() => setAll(true)} />
      )}
    </>
  );
}

function HostRow({ host: h, guests }: { host: Host; guests: Guest[] }) {
  const t = useT();
  const id = `systems/hosts/${h.id}`;
  return (
    <div className="host-row">
      <MachineBox id={`${id}/box`} host={h} guests={guests} room={6} rest={`/hosts/${encodeURIComponent(h.id)}`} linked />
      <Facts>
        <Fact id={`${id}/cpu`} name="CPU" value={pct(h.usage.cpu_pct)}>
          {pct(h.usage.cpu_pct)}<Meter id={`${id}/cpu/meter`} name={`CPU ${h.name}`} value={h.usage.cpu_pct} max={100} />
        </Fact>
        <Fact id={`${id}/memory`} name={t("Memory")} value={`${gb(h.usage.memory_mb)} / ${gb(h.capacity.memory_mb)}`}>
          {gb(h.usage.memory_mb)} / {gb(h.capacity.memory_mb)}<Meter id={`${id}/memory/meter`} name={`${t("Memory")} ${h.name}`} value={h.usage.memory_mb} max={h.capacity.memory_mb} />
        </Fact>
        <Fact id={`${id}/running`} name={t("VMs and containers running")} value={`${h.running} / ${h.guests}`} />
        <Fact id={`${id}/updates`} name="Updates" value={h.updates ? String(h.updates) : h.update_problem ? t("Unknown") : "–"} state={h.updates ? "warning" : undefined}>
          {h.updates ? <span className="pill warn">{h.updates}</span> : !h.update_problem && "–"}
          {h.update_problem && <span className="muted small" title={updateProblem(t, h)}>{t("Unknown")}</span>}
        </Fact>
      </Facts>
    </div>
  );
}

export function GuestTable({ id, guests }: { id: string; guests: Guest[] }) {
  const t = useT();
  const states = useStates();
  return (
    <Section id={`${id}-box`} title={null} name={t("VMs and containers")} flush>
      <Table id={id} name={t("VMs and containers")} items={guests} idOf={(g) => g.id} nameOf={(g) => g.name} empty={t("No VMs or containers.")}
        columns={[
          { key: "name", name: t("Name"), cell: (g) => (
            <Link id={`${id}/${g.id}/open`} name={g.name} to={`/guests/${encodeURIComponent(g.id)}`}>
              <b>{g.name}</b><span className="sub">{g.template ? t("Template") : g.image ?? `#${g.native_id}`}</span>
            </Link>
          ) },
          { key: "kind", name: t("Kind"), cell: (g) => <>{guestKind(g)}<span className="sub">{g.platform === "proxmox" ? "Proxmox" : g.kind === "container" ? "Podman" : "libvirt"}</span></> },
          { key: "host", name: "Host", cell: (g) => g.host_name },
          { key: "address", name: t("Address"), cell: (g) => <span className="mono">{g.nics.flatMap((n) => n.ips)[0] ?? "–"}</span> },
          { key: "vlan", name: "VLAN", numbers: true, cell: (g) => g.nics.map((n) => n.vlan).filter(Boolean).join(", ") || "–" },
          { key: "state", name: t("State"), cell: (g) => <Pill state={g.template ? "unknown" : g.state}>{g.template ? states.guest(g).word : undefined}</Pill> },
        ]} />
    </Section>
  );
}
