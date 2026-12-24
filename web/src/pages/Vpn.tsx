import { useState } from "react";
import { api, type Job } from "../api";
import { Empty, Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Choice, Fact, Facts, Link, Section, State, Table } from "../elements";
import { useCan, useData, useT, useTn } from "../lib";
import { Flow } from "../look/drawings";
import "./network/vpn.css";

type Live = { endpoint: string | null; latest_handshake: number; received: number; sent: number };
type Access = "cluster" | "network";
type Peer = { name: string; address: string; direction: "peer_dials" | "hub_dials"; endpoint: string | null; access: Access; live?: Live | null };
type State_ = { vpn: { hub_node: string; vip: string; endpoint: string; subnet: string; networks: string[]; peers: Peer[]; moved_at: string | null } | null; hub_name?: string; error?: string | null; now?: number };
type Candidate = { node_id: string; name: string; score: number; reasons: string[]; usable: boolean };

const ADD = "/infra/add?where=external";

/** The site VPN: who is connected and what they reach, where it runs, and moving it while it runs. */
export function VpnTab() {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<State_>("/api/vpn", ["job", "tick"]);
  const [moving, setMoving] = useState(false);
  const flow = useJobFlow();
  const plan = useData<{ candidates: Candidate[] }>(moving ? "/api/onboarding/vpn-plan" : null, []);
  if (!data) return <Loading />;
  if (!data.vpn) {
    return (
      <Section id="network/vpn/none" name="VPN" sub="WireGuard">
        <Empty>{t("No VPN yet. It is set up automatically when you add the first external host.")}</Empty>
        {isAdmin && <div className="row vpn-centre"><Link id="network/vpn/none/add" name={t("Add an external host")} look="primary" icon="plus" to={ADD} /></div>}
      </Section>
    );
  }
  const vpn = data.vpn;
  const hub = data.hub_name ?? vpn.hub_node;
  const up = (p: Peer) => Boolean(p.live?.latest_handshake) && (data.now ?? 0) - p.live!.latest_handshake < 180;
  const state = (p: Peer) => ({ tone: up(p) ? "ok" as const : "bad" as const, word: up(p) ? t("connected") : t("no connection") });
  const reach: Record<Access, string> = { cluster: t("Only OpsTend"), network: t("My whole network") };
  return (
    <>
      <Section id="network/vpn/way" name={t("The way through the VPN")}>
        <Flow label={t("Way through the VPN: {hosts} to the VPN service on {node} and your network", { hosts: tn("{count} host", "{count} hosts", vpn.peers.length), node: hub })} stages={[
          ...(vpn.peers.length ? [{ things: vpn.peers.map((p) => ({ key: p.name, name: p.name, note: `${p.address} · ${reach[p.access]}`, state: state(p) })) }] : []),
          { by: vpn.peers.length ? "WireGuard" : undefined, things: [{ key: "/hub", name: t("VPN service on {node}", { node: hub }), note: vpn.vip.split("/")[0] }] },
          { things: [{ key: "/network", name: t("Your network"), note: vpn.networks.join(", ") }] },
        ]} />
      </Section>
      <Section id="network/vpn/hosts" name={t("Connected hosts")} flush action={isAdmin && <Link id="network/vpn/hosts/add" name={t("Add")} look="plain" small icon="plus" to={ADD} />}>
        <Table id="network/vpn/peers" name={t("Connected hosts")} items={vpn.peers} idOf={(p) => encodeURIComponent(p.name)} nameOf={(p) => p.name} stateOf={(p) => (up(p) ? "ok" : "problem")} columns={[
          { key: "host", name: "Host", cell: (p) => <b>{p.name}</b> },
          { key: "address", name: t("VPN address"), cell: (p) => <span className="mono">{p.address}</span> },
          { key: "access", name: t("May reach"), cell: (p) => (isAdmin ? <MayReach peer={p} names={reach} start={flow.start} reload={reload} /> : reach[p.access]) },
          { key: "direction", name: t("Direction"), cell: (p) => <span className="small">{p.direction === "hub_dials" ? t("your network dials it") : t("it dials your network")}</span> },
          { key: "remote", name: t("Remote address"), cell: (p) => <span className="mono small vpn-address">{p.live?.endpoint ?? p.endpoint ?? "–"}</span> },
          { key: "state", name: t("State"), cell: (p) => <State tone={state(p).tone}>{state(p).word}</State> },
        ]} />
      </Section>
      <Section id="network/vpn/service" name={t("VPN service on {node}", { node: hub })} sub={t("WireGuard, movable while it runs")}
        action={isAdmin && <Button id="network/vpn/service/relocate" name={t("Relocate")} icon="move" effect="look" onPress={() => setMoving((m) => !m)} />}>
        {data.error && <div className="banner warn" role="alert">{data.error}</div>}
        <Facts>
          <Fact id="network/vpn/service/vip" name={t("Fixed address in your network")} value={vpn.vip.split("/")[0]}><span className="mono">{vpn.vip.split("/")[0]}</span></Fact>
          <Fact id="network/vpn/service/endpoint" name={t("Peers connect to")} value={vpn.endpoint}><span className="mono">{vpn.endpoint}</span></Fact>
          <Fact id="network/vpn/service/subnet" name={t("VPN network")} value={vpn.subnet}><span className="mono">{vpn.subnet}</span></Fact>
          <Fact id="network/vpn/service/networks" name={t("Reachable through the VPN")} value={vpn.networks.join(", ")}><span className="mono">{vpn.networks.join(", ")}</span></Fact>
        </Facts>
        {moving && (
          <div className="stack vpn-targets" data-testid="vpn-targets">
            <p className="small muted">{t("The new host takes over the keys, the fixed address and the live connections. If the peers do not come back, OpsTend switches back.")}</p>
            {!plan.data && <Loading />}
            {plan.data?.candidates.filter((c) => c.usable && c.node_id !== vpn.hub_node).map((c) => (
              <div key={c.node_id} className="item">
                <div className="row between"><b>{c.name}</b>
                  <Button id={`network/vpn/service/move/${encodeURIComponent(c.node_id)}`} name={t("Move here")} small look="primary" effect="change" call="POST /api/vpn/move"
                    onPress={() => flow.start(() => api.post<Job>("/api/vpn/move", { target: c.node_id }).finally(() => { setMoving(false); reload(); }))} />
                </div>
                <span className="small muted">{c.reasons.join(" · ")}</span>
              </div>
            ))}
          </div>
        )}
      </Section>
      {flow.dialog}
    </>
  );
}

/** What one host may reach: chosen first, then prepared as a job. */
function MayReach({ peer, names, start, reload }: { peer: Peer; names: Record<Access, string>; start: ReturnType<typeof useJobFlow>["start"]; reload: () => void }) {
  const t = useT();
  const [chosen, setChosen] = useState<Access | null>(null);
  const value = chosen ?? peer.access;
  const id = `network/vpn/peers/${encodeURIComponent(peer.name)}`;
  return (
    <div className="stack vpn-reach">
      <Choice id={`${id}/access`} name={t("What {host} may reach", { host: peer.name })} labelHidden value={value} onChange={(v) => setChosen(v as Access)}
        options={(["cluster", "network"] as const).map((v) => ({ value: v, name: names[v] }))} />
      {value !== peer.access && <Button id={`${id}/prepare`} name={t("Prepare")} small look="primary" effect="change" call="POST /api/vpn/access"
        onPress={() => start(() => api.post<Job>("/api/vpn/access", { peer: peer.name, access: value }).finally(() => { setChosen(null); reload(); }))} />}
    </div>
  );
}
