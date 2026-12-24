// The network: what needs a person first and the network drawn, then the map, the devices and
// clients, the networks and their rules, the path check, the VPN and where it is all read from.
import { Loading } from "../components/Loading";
import { Tabs } from "../elements";
import { useData, useRoute, useT } from "../lib";
import { NetworkSources } from "./NetworkSources";
import { Clients, Devices } from "./network/lists";
import { TopologyView } from "./network/map";
import { Overview } from "./network/overview";
import { PathCheck } from "./network/path";
import type { NetworkData } from "./network/types";
import { Vlans } from "./network/vlans";
import { VpnTab } from "./Vpn";
import "./network/network.css";

export { canDo } from "./network/types";

export function Network() {
  const t = useT();
  const sub = useRoute().path.split("/")[2] ?? "";
  const { data } = useData<NetworkData>("/api/network");
  if (!data) return <Loading />;
  const tab = (key: string, name: string, count?: number) => ({ key, name, count, path: key === "overview" ? "/network" : `/network/${key}` });
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow">{t("Network sources")} · Proxmox · Linux · VPN</div>
          <h1>{t("Network")}</h1>
        </div>
      </div>
      <Tabs id="network/tabs" name={t("Network")} wrap current={sub || "overview"} items={[
        tab("overview", t("Overview")),
        tab("topology", t("Topology")),
        tab("devices", t("Devices and ports"), data.devices.length),
        tab("clients", "Clients", data.clients.length),
        tab("vlans", t("Networks and firewall"), data.networks.length),
        tab("path", t("Check a path")),
        tab("sources", t("Sources")),
        tab("vpn", "VPN"),
      ]} />
      {sub === "" && <Overview data={data} />}
      {sub === "topology" && <TopologyView />}
      {sub === "devices" && <Devices data={data} />}
      {sub === "clients" && <Clients data={data} />}
      {sub === "vlans" && <Vlans data={data} />}
      {sub === "path" && <PathCheck data={data} />}
      {sub === "vpn" && <VpnTab />}
      {sub === "sources" && <NetworkSources />}
    </>
  );
}
