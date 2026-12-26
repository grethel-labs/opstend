// A network device: what can be done with it, what is wrong, and what is plugged into it.
import { api, type Device, type Insight, type Job } from "../../api";
import { Empty, Loading } from "../../components/Loading";
import { Pill } from "../../components/Pill";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Fact, Facts, Link, Meter, Section, Table, type ActionResult, Waits } from "../../elements";
import { speed, useCan, useData, useT } from "../../lib";
import { canDo } from "../Network";
import { useSources } from "../NetworkSources";
import { InsightList } from "./insights";
import "../systems/systems.css";

export function DeviceDetail({ id }: { id: string }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data } = useData<{ devices: Device[]; insights: Insight[] }>("/api/network");
  const { data: sources, waiting: unread } = useSources();
  if (!data) return <Loading />;
  const d = data.devices.find((x) => x.id === id);
  if (!d) return <Empty>{t("Device not found.")}</Empty>;
  const can = (action: string) => canDo(sources, d.sources, action);
  const from = (sources ?? []).filter((s) => (d.sources ?? []).includes(s.id));
  const used = d.ports.reduce((s, p) => s + (p.poe_watts ?? 0), 0);
  const step = (action: string, params: Record<string, unknown>, title: string): Promise<ActionResult> =>
    flow.start(() => api.post<Job>("/api/jobs", { title, target: d.id, steps: [{ action, params: { device: d.id, ...params } }] }));
  return (
    <>
      <Waits on={unread} />
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="device/list" name={t("Network devices")} to="/network/devices" /> · {d.site}</div>
          <h1>{d.name}</h1>
          <p className="muted">{d.model} · {d.address} · Firmware {d.firmware}</p>
          {from.length > 0 && <p className="small muted" data-testid="device-sources">{t("Reported by")}: {from.map((s) => `${s.about.label ?? s.type}: ${s.name}`).join(", ")}</p>}
        </div>
        <div className="row detail-actions">
          <Pill state={d.health} />
          <Link id="device/map" name={t("On the map")} to={`/network/topology?focus=${encodeURIComponent(d.id)}`} look="plain" icon="map" />
        </div>
      </div>
      {canAct && (can("device_upgrade") || can("device_restart")) && (
        <div className="row detail-actions">
          {d.upgrade_to && can("device_upgrade") && <Button id="device/upgrade" name={t("Install firmware {upgrade_to}", { upgrade_to: d.upgrade_to })} icon="download" look="primary" effect="change"
            onPress={() => step("network.device_upgrade", {}, t("Firmware {upgrade_to} on {d_name}", { upgrade_to: d.upgrade_to!, d_name: d.name }))} />}
          {can("device_restart") && <Button id="device/restart" name={t("Restart")} icon="refresh" effect="change" onPress={() => step("network.device_restart", {}, t("Restart {d_name}", { d_name: d.name }))} />}
        </div>
      )}
      <InsightList items={data.insights.filter((i) => i.objects.includes(d.id))} />
      {d.poe_budget_watts ? (
        <Section id="device/poe" name="PoE">
          <Facts>
            <Fact id="device/poe/power" name={t("Power")} value={`${used.toFixed(1)} / ${d.poe_budget_watts} W`}>
              {used.toFixed(1)} / {d.poe_budget_watts} W<Meter id="device/poe/power/meter" name={t("Power")} value={used} max={d.poe_budget_watts} />
            </Fact>
          </Facts>
        </Section>
      ) : null}
      <Section id="device/ports" name={t("Ports")} sub={t("Speed, VLANs, PoE and what is connected")} flush>
        <Table id="device/ports/list" name={t("Ports")} items={d.ports} idOf={(p) => String(p.index)} nameOf={(p) => p.name || String(p.index)}
          columns={[
            { key: "port", name: "Port", cell: (p) => <><b>{p.index}</b><span className="sub">{p.name}{p.is_uplink ? " · Uplink" : ""}</span></> },
            { key: "connected", name: t("Connected"), cell: (p) => <>{p.lldp?.name ?? (p.up ? t("active") : <span className="muted">{t("free")}</span>)}{p.lldp && <span className="sub mono">{p.lldp.port}</span>}</> },
            { key: "speed", name: t("Speed"), numbers: true, cell: (p) => p.up ? <>{speed(p.speed_mbps)}{p.max_speed_mbps && p.speed_mbps && p.speed_mbps < p.max_speed_mbps ? <span className="pill warn">{t("max")} {speed(p.max_speed_mbps)}</span> : null}</> : "–" },
            { key: "vlan", name: "VLAN", numbers: true, cell: (p) => <>{p.native_vlan ?? 1}{p.tagged_vlans.length ? ` + ${p.tagged_vlans.join(", ")}` : ""}<span className="sub">{p.profile ?? ""}</span></> },
            { key: "poe", name: "PoE", numbers: true, cell: (p) => p.poe_watts ? `${p.poe_watts} W` : "–" },
            { key: "errors", name: t("Errors"), numbers: true, cell: (p) => p.rx_errors + p.tx_errors || "–" },
            { key: "do", name: t("Actions"), cell: (p) => canAct && p.poe_enabled && can("poe_cycle") ? <Button id={`device/ports/list/${p.index}/poe`} name={t("PoE restart")} small effect="change" onPress={() => step("network.poe_cycle", { port: p.index }, t("Power-cycle port {p_index}", { p_index: p.index }))} /> : "–" },
          ]} />
      </Section>
      {flow.dialog}
    </>
  );
}
