import { useState } from "react";
import { api, type Job } from "../api";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading, useJobFlow } from "../components/ui";
import { href, useCan, useData, useT } from "../lib";

type Live = { endpoint: string | null; latest_handshake: number; received: number; sent: number };
type Peer = { name: string; address: string; direction: "peer_dials" | "hub_dials"; endpoint: string | null; access: "cluster" | "network"; live?: Live | null };
type State = { vpn: { hub_node: string; vip: string; endpoint: string; subnet: string; networks: string[]; peers: Peer[]; moved_at: string | null } | null; hub_name?: string; error?: string | null; now?: number };
type Candidate = { node_id: string; name: string; score: number; reasons: string[]; usable: boolean };

/** The site VPN: where it runs, who is connected, and moving it while it runs. */
export function VpnTab() {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<State>("/api/vpn", ["job", "tick"]);
  const [moving, setMoving] = useState(false);
  const flow = useJobFlow();
  const plan = useData<{ candidates: Candidate[] }>(moving ? "/api/onboarding/vpn-plan" : null, []);
  if (!data) return <Loading />;
  if (!data.vpn) {
    return (
      <Card title="VPN" sub="WireGuard">
        <Empty>{t("No VPN yet. It is set up automatically when you add the first external host.")}</Empty>
        {isAdmin && <div className="row" style={{ justifyContent: "center" }}><a className="btn primary" href={href("/infra/add?where=external")}><Icon name="plus" size={14} />{t("Add an external host")}</a></div>}
      </Card>
    );
  }
  const vpn = data.vpn;
  const age = (l?: Live | null) => (l && l.latest_handshake ? (data.now ?? 0) - l.latest_handshake : null);
  return (
    <>
      <Card title={t("VPN service on {node}", { node: data.hub_name ?? vpn.hub_node })} sub={t("WireGuard, movable while it runs")}
        action={isAdmin && <button className="btn" onClick={() => setMoving((m) => !m)} data-zorec="vpn-move"><Icon name="move" size={14} />{t("Relocate")}</button>}>
        {data.error && <div className="banner warn">{data.error}</div>}
        <div className="facts">
          <dl>
            <dt>{t("Fixed address in your network")}</dt><dd className="mono">{vpn.vip.split("/")[0]}</dd>
            <dt>{t("Peers connect to")}</dt><dd className="mono">{vpn.endpoint}</dd>
            <dt>{t("VPN network")}</dt><dd className="mono">{vpn.subnet}</dd>
            <dt>{t("Reachable through the VPN")}</dt><dd className="mono">{vpn.networks.join(", ")}</dd>
          </dl>
        </div>
        {moving && (
          <div className="stack" style={{ marginTop: 12 }} data-testid="vpn-targets">
            <p className="small muted">{t("The new host takes over the keys, the fixed address and the live connections. If the peers do not come back, OpsTend switches back.")}</p>
            {!plan.data && <Loading />}
            {plan.data?.candidates.filter((c) => c.usable && c.node_id !== vpn.hub_node).map((c) => (
              <div key={c.node_id} className="item">
                <div className="row between"><b>{c.name}</b>
                  <button className="btn small primary" onClick={() => flow.start(() => api.post<Job>("/api/vpn/move", { target: c.node_id }).finally(() => { setMoving(false); reload(); }))}>{t("Move here")}</button>
                </div>
                <span className="small muted">{c.reasons.join(" · ")}</span>
              </div>
            ))}
          </div>
        )}
      </Card>
      <Card title={t("Connected hosts")} flush action={isAdmin && <a className="btn small" href={href("/infra/add?where=external")}><Icon name="plus" size={14} />{t("Add")}</a>}>
        <div className="table-wrap" tabIndex={0}><table>
          <thead><tr><th>Host</th><th>{t("VPN address")}</th><th>{t("May reach")}</th><th className="hide-sm">{t("Direction")}</th><th className="hide-sm">{t("Remote address")}</th><th>{t("State")}</th></tr></thead>
          <tbody>
            {vpn.peers.map((p) => {
              const seconds = age(p.live);
              const up = seconds !== null && seconds < 180;
              return (
                <tr key={p.name}>
                  <td><b>{p.name}</b></td>
                  <td className="mono">{p.address}</td>
                  <td>
                    {isAdmin ? (
                      <select className="field" aria-label={t("What {host} may reach", { host: p.name })} value={p.access}
                        onChange={(e) => flow.start(() => api.post<Job>("/api/vpn/access", { peer: p.name, access: e.target.value }).finally(reload))}>
                        <option value="cluster">{t("Only OpsTend")}</option>
                        <option value="network">{t("My whole network")}</option>
                      </select>
                    ) : p.access === "network" ? t("My whole network") : t("Only OpsTend")}
                  </td>
                  <td className="hide-sm small">{p.direction === "hub_dials" ? t("your network dials it") : t("it dials your network")}</td>
                  <td className="hide-sm mono small">{p.live?.endpoint ?? p.endpoint ?? "–"}</td>
                  <td>{up ? <span className="pill ok">{t("connected")}</span> : <span className="pill bad">{t("no connection")}</span>}</td>
                </tr>
              );
            })}
          </tbody>
        </table></div>
      </Card>
      {flow.dialog}
    </>
  );
}
