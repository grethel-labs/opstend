// One machine: what waits or is wrong first, then what runs on it, then how busy it is.
import { useEffect, useState } from "react";
import { platformLabel, type Finding, type Guest, type Host, type Insight } from "../../api";
import { ConsolePanel } from "../../components/ConsolePanel";
import { HostMemory } from "../../components/HostMemory";
import { HostStorage } from "../../components/HostStorage";
import { Loading } from "../../components/Loading";
import { Pill } from "../../components/Pill";
import { Button, Fact, Facts, Link, List, Meter, Section, State, Text } from "../../elements";
import { linkedElement } from "../../elements/links";
import { gb, go, pct, useCan, useData, useLang, useT, useTn, when } from "../../lib";
import { GuestTable } from "../Infrastructure";
import { PublishPort } from "../PublicEntry";
import { MachineBox } from "../systems/box";
import { useStates } from "../systems/words";
import { InsightList } from "./insights";
import { HostRules, type UpdateMode } from "./rules";
import "../systems/systems.css";

type Update = { id: string; notes: string; current: string; available: string; security: boolean };
type Bridge = { name: string; vlan_aware: boolean; ports: string[]; address: string | null };
/** So many updates stand open; more would push the machine itself off the screen. */
const UPDATES = 3;

/** `?el=host/guests` scrolls to the table and marks it; a keyboard also has to arrive there. The
 * address loses the part again, so that the same link leads there a second time. */
function useFocusOnGuests(there: boolean) {
  useEffect(() => {
    if (!there) return;
    let clear = 0;
    const focus = () => {
      if (linkedElement(location.hash) !== "host/guests") return;
      const from = document.activeElement;
      const arrive = () => {
        const table = document.querySelector<HTMLElement>('[data-el="host/guests"]');
        table?.focus({ preventScroll: true });
        // Not drawn yet, something above it still waits: again, unless the person went elsewhere.
        if (table && document.activeElement !== table && document.activeElement === from) clear = window.setTimeout(arrive, 50);
        // After whoever else reads the address: it marks the table.
        else clear = window.setTimeout(() => history.replaceState(history.state, "", location.hash.split("?")[0]));
      };
      window.clearTimeout(clear);
      arrive();
    };
    focus();
    addEventListener("hashchange", focus);
    return () => {
      window.clearTimeout(clear);
      removeEventListener("hashchange", focus);
    };
  }, [there]);
}

type Detail = { host: Host; guests: Guest[]; updates: Update[]; findings: Finding[]; insights: Insight[]; bridges: Bridge[]; update_mode: UpdateMode | null };

export function HostDetail({ id }: { id: string }) {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const lang = useLang();
  const states = useStates();
  const { data, reload } = useData<Detail>(`/api/hosts/${encodeURIComponent(id)}`);
  const [allUpdates, setAllUpdates] = useState(false);
  // An old link by the Proxmox node's id leads to the machine it is part of.
  useEffect(() => {
    if (data && data.host.id !== id) go(`/hosts/${encodeURIComponent(data.host.id)}`);
  }, [data, id]);
  useFocusOnGuests(!!data);
  if (!data) return <Loading />;
  const h = data.host;
  const pve = h.proxmox;
  const state = states.host(h);
  const updates = [...data.updates].sort((a, b) => Number(b.security) - Number(a.security));
  const facts: [string, string, string][] = [
    ["platform", t("Platform"), platformLabel(h)],
    ["version", t("Version"), h.version || "–"],
    ...(pve ? [
      ["pve-cluster", t("Proxmox cluster"), pve.cluster || "–"],
      ["pve-storage", t("Proxmox storage"), `${pve.usage.disk_gb ?? "–"} / ${pve.capacity.disk_gb} GB`],
    ] as [string, string, string][] : []),
    ["traits", t("Traits"), h.tags.join(" · ") || "–"],
    ["source", t("Source"), h.observed ? `${h.observed.source}, ${when(h.observed.observed_at, lang)}` : "–"],
  ];
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="host/back" name="Hosts" to="/infra" /> · {h.site}</div>
          <h1>{h.name}</h1>
          <p className="muted" data-testid="host-kind">{platformLabel(h)} · {h.os} · {h.address}{h.hostname && h.hostname !== h.name && <> · <span data-testid="machine-name">{t("Machine name: {name}", { name: h.hostname })}</span></>}</p>
        </div>
        <div className="row detail-actions" data-together="">
          <State tone={state.tone}>{state.word}</State>
          <Link id="host/map" name={t("On the map")} to={`/network/topology?focus=${encodeURIComponent(h.id)}`} look="plain" icon="map" />
          <PublishPort preset={{ kind: "host", id: h.id }} />
        </div>
      </div>
      {(data.updates.length > 0 || h.stale) && (
        <Section id="host/attention" name={t("Waiting for you")} state="warning" flush>
          {h.stale && <div className="item"><Text id="host/attention/stale" name={t("Data stale")}>{t("Data stale")}</Text></div>}
          {updates.length > 0 && <div className="item"><Text id="host/attention/count" name="Updates">{tn("{count} update waits.", "{count} updates wait.", updates.length)}</Text></div>}
          <List id="host/attention/updates" name="Updates" items={allUpdates ? updates : updates.slice(0, UPDATES)} idOf={(u) => u.id} nameOf={(u) => u.notes || u.id}>
            {(u) => (
              <div className="item small">
                <div className="row between"><b>{u.notes || u.id}</b>{u.security && <span className="pill bad">{t("Security")}</span>}</div>
                <span className="muted mono">{u.current} → {u.available}</span>
              </div>
            )}
          </List>
          {!allUpdates && updates.length > UPDATES && (
            <div className="item"><Button id="host/attention/all" name={tn("Show all {count} update", "Show all {count} updates", updates.length)} effect="look" onPress={() => setAllUpdates(true)} /></div>
          )}
        </Section>
      )}
      <InsightList items={data.insights} />
      <MachineBox id="host/box" host={h} guests={data.guests} room={23} rest={`/hosts/${encodeURIComponent(h.id)}?el=host/guests`} />
      {data.updates.length === 0 && <Text id="host/up-to-date" name="Updates" quiet>{t("Up to date.")}</Text>}
      <div className={isAdmin && h.platform === "linux" ? "halves" : "grid"}>
        <Section id="host/load" name={t("Load")}>
          <Facts>
            <Fact id="host/load/cpu" name="CPU" value={pct(h.usage.cpu_pct)}>
              {pct(h.usage.cpu_pct)} · {tn("{count} core", "{count} cores", h.capacity.cpu_cores)}<Meter id="host/load/cpu/meter" name={`CPU ${h.name}`} value={h.usage.cpu_pct} max={100} />
            </Fact>
            <Fact id="host/load/memory" name={t("Memory")} value={`${gb(h.usage.memory_mb)} / ${gb(h.capacity.memory_mb)}`}>
              {gb(h.usage.memory_mb)} / {gb(h.capacity.memory_mb)}<Meter id="host/load/memory/meter" name={`${t("Memory")} ${h.name}`} value={h.usage.memory_mb} max={h.capacity.memory_mb} />
            </Fact>
            <Fact id="host/load/storage" name={t("Storage")} value={`${h.usage.disk_gb ?? "–"} / ${h.capacity.disk_gb} GB`}>
              {h.usage.disk_gb ?? "–"} / {h.capacity.disk_gb} GB<Meter id="host/load/storage/meter" name={`${t("Storage")} ${h.name}`} value={h.usage.disk_gb} max={h.capacity.disk_gb} />
            </Fact>
          </Facts>
        </Section>
        {isAdmin && h.platform === "linux" && <ConsolePanel target={`host:${h.id}`} label={h.name} kind="terminal" />}
      </div>
      {h.platform === "linux" && <HostStorage key={h.id} hostId={h.id} />}
      {h.platform === "linux" && <HostMemory hostId={h.id} />}
      <h2>{t("VMs and containers")}</h2>
      <GuestTable id="host/guests" guests={data.guests} />
      <div className="grid split">
        <div className="grid">
          <Section id="host/facts" name={t("Facts")}>
            <Facts>{facts.map(([key, name, value]) => <Fact key={key} id={`host/facts/${key}`} name={name} value={value} />)}</Facts>
          </Section>
          <Section id="host/bridges" name={t("Network bridges")} flush>
            <List id="host/bridges/list" name={t("Network bridges")} items={data.bridges} idOf={(b) => b.name} nameOf={(b) => b.name} empty="–">
              {(b) => (
                <div className="item small">
                  <div className="row between"><b>{b.name}</b>{b.vlan_aware ? <Pill state="ok">VLAN-aware</Pill> : <Pill state="unknown">{t("no VLAN")}</Pill>}</div>
                  <span className="muted">{b.address ?? "–"} · {b.ports.join(", ")}</span>
                </div>
              )}
            </List>
          </Section>
        </div>
        <div className="grid">
          <HostRules hostId={h.id} mode={data.update_mode} isAdmin={isAdmin} linux={h.platform === "linux"} onSaved={reload} />
        </div>
      </div>
    </>
  );
}
