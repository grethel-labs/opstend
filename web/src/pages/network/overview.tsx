// First what OpsTend found, then the network as a drawing that leads to its parts.
import { api, type Job } from "../../api";
import { Empty } from "../../components/Loading";
import { Pill } from "../../components/Pill";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Link, List, Section } from "../../elements";
import { useCan, useT, useTn } from "../../lib";
import { Flow, type Thing } from "../../look/drawings";
import { PublicEntries } from "../PublicEntry";
import type { NetworkData } from "./types";

export function Overview({ data }: { data: NetworkData }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  return (
    <>
      <Section id="network/findings" name={t("What OpsTend finds in the network")}
        sub={t("Joins switch ports, VLANs, Proxmox bridges, VMs, containers and firewall – more than any single system sees.")} flush>
        <List id="network/findings/list" name={t("Insights")} items={data.insights} idOf={(i) => i.id} nameOf={(i) => i.title}
          stateOf={(i) => (i.severity === "critical" || i.severity === "high" ? "problem" : "warning")} empty={t("Nothing unusual.")}>
          {(i) => (
            <div className={`item sev-stripe ${i.severity}`}>
              <div className="row between"><span className="title">{i.title}</span><Pill state={i.severity} /></div>
              <span className="muted small">{i.detail}</span>
              {i.fix?.unavailable && <span className="small" data-testid="fix-unavailable"><b>{t("Not possible from OpsTend yet:")}</b> {i.fix.unavailable}</span>}
              <div className="row">
                {i.fix && canAct && !i.fix.unavailable && <Button id={`network/findings/list/${i.id}/fix`} name={i.fix.summary} look="primary" small effect="change" call="POST /api/network/insights/{}/fix"
                  onPress={() => flow.start(() => api.post<Job>(`/api/network/insights/${i.id}/fix`))} />}
                {i.objects[0] && <Link id={`network/findings/list/${i.id}/map`} name={t("Show on map")} look="plain" small icon="map"
                  to={`/network/topology?focus=${encodeURIComponent(i.objects[0])}&layers=physical,network`} />}
              </div>
            </div>
          )}
        </List>
      </Section>
      <Shape data={data} />
      <div className="grid cols-2">
        <Tunnels data={data} />
        <PublicEntries />
      </div>
      {flow.dialog}
    </>
  );
}

/** From outside to the clients, each box with its number. */
function Shape({ data }: { data: NetworkData }) {
  const t = useT();
  const tn = useTn();
  const upgrades = data.devices.filter((d) => d.upgrade_to).length;
  const wifi = data.clients.filter((c) => !c.wired).length;
  const devices = tn("{count} device", "{count} devices", data.devices.length);
  const clients = tn("{count} client", "{count} clients", data.clients.length);
  const networks = tn("{count} network", "{count} networks", data.networks.length);
  const thing = (key: string, name: string, count: string, note: string, path: string): Thing =>
    ({ key, name, note: `${count} · ${note}`, to: { id: `network/shape/${key}`, path } });
  return (
    <Section id="network/shape" name={t("The network at a glance")} action={<Link id="network/shape/map" name={t("Open the map")} look="plain" small icon="map" to="/network/topology" />}>
      <Flow label={t("Your network: {devices}, {clients}, {networks}", { devices, clients, networks })} stages={[
        { things: [{ key: "internet", name: "Internet" }] },
        { things: [thing("devices", t("Devices"), devices, upgrades ? t("{upgrades} with new firmware", { upgrades }) : t("Firmware current"), "/network/devices")] },
        { things: [thing("networks", t("Networks"), networks, tn("{count} firewall rule", "{count} firewall rules", data.firewall.length), "/network/vlans")] },
        { things: [thing("clients", "Clients", clients, t("{wifi} on Wi-Fi", { wifi }), "/network/clients")] },
      ]} />
    </Section>
  );
}

function Tunnels({ data }: { data: NetworkData }) {
  const t = useT();
  return (
    <Section id="network/tunnels" name={t("VPN tunnels")} flush>
      {data.tunnels.length === 0 && <Empty>–</Empty>}
      {data.tunnels.length > 0 && <List id="network/tunnels/list" name={t("VPN tunnels")} items={data.tunnels} idOf={(x) => x.id} nameOf={(x) => x.name}
        stateOf={(x) => (x.up === false ? "problem" : x.up ? "ok" : undefined)}>
        {(x) => (
          <div className="item small" data-testid="vpn-tunnel">
            <div className="row between">
              <b>{x.name}</b>
              {x.up === null ? <Pill state="unknown" /> : <Pill state={x.up ? "ok" : "critical"}>{x.up ? t("up") : t("down")}</Pill>}
            </div>
            <span className="muted mono">{x.a_name} ⇄ {x.b_name}</span>
            <span className="muted small">
              {x.source === "vpn" ? t("OpsTend VPN") : x.source === "unifi" ? "UniFi" : x.source}
              {x.remote ? ` · ${x.remote}` : ""}
              {x.networks.length > 0 ? ` · ${x.networks.join(", ")}` : ""}
            </span>
          </div>
        )}
      </List>}
      {data.tunnels.some((x) => x.source === "vpn") && <div className="item small"><Link id="network/tunnels/vpn" name={t("Show the VPN")} to="/network/vpn" /></div>}
    </Section>
  );
}
