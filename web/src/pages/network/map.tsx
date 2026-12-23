// The network map: what to show, the drawing itself, what was chosen on it and what it all means.
import { useState } from "react";
import { RoleLegend } from "../../components/ServiceRole";
import { Topology } from "../../components/Topology";
import type { Hook } from "../../components/MapNodes";
import { detailsOf } from "../../components/MapNodes";
import { Link, Section, Switch, Text } from "../../elements";
import { useRoute, useT } from "../../lib";

export function TopologyView() {
  const t = useT();
  const { params } = useRoute();
  const [layers, setLayers] = useState<string[]>((params.get("layers") ?? "physical").split(","));
  const [clients, setClients] = useState(false);
  const [selected, setSelected] = useState<Hook | null>(null);
  const toggle = (l: string) => setLayers((cur) => cur.includes(l) ? cur.filter((x) => x !== l) : [...cur, l]);
  const link = selected && detailsOf(selected);
  return (
    <>
      <Section id="network/map" name={t("Placement and connections")} sub={t("Click an element. The map keeps a fixed aspect ratio and lays itself out to fit.")} flush>
        <div className="row map-layers">
          {[["physical", t("Cabling")], ["network", t("Networks, VMs and containers")], ["access", t("VPN and access")]].map(([key, name]) => (
            <Switch key={key} id={`network/map/layer/${key}`} name={name} effect="look" on={layers.includes(key)} onChange={() => toggle(key)} />
          ))}
          <Switch id="network/map/layer/clients" name="Clients" effect="look" on={clients} onChange={setClients} />
        </div>
        <Topology id="network/map" layers={layers.length ? layers : ["physical"]} clients={clients} focus={params.get("focus") ?? undefined} onSelect={setSelected} />
      </Section>
      <div className="grid cols-2">
        <Section id="network/selection" name={t("Selection")} title={selected ? selected.name : t("Selection")}>
          {!selected && <p className="muted">{t("Select a device, host, VM or container on the map. Red elements have an insight, dashed lines are slow or faulty.")}</p>}
          {selected && (
            <div className="row">
              <span className="pill plain">{selected.kind}</span>
              <span className="mono small">{selected.id}</span>
              {link && <Link id="network/selection/details" name={t("Open details")} look="plain" icon="arrow" to={link} />}
              <Link id="network/selection/path" name={t("Check path to it")} look="plain" to={`/network/path?dst=${encodeURIComponent(selected.id)}`} />
            </div>
          )}
        </Section>
        <Legend roles={layers.includes("network")} />
      </div>
    </>
  );
}

/** What the fillings and the lines of the map mean, in words. */
function Legend({ roles }: { roles: boolean }) {
  const t = useT();
  const states = [["ok", t("fine")], ["warning", t("notice")], ["critical", t("problem")], ["maintenance", t("Maintenance")], ["unknown", t("Unknown")]];
  // The pattern and the word say what a line is; the colour only repeats it.
  const lines = [
    ["solid", t("Cable")], ["dashed slow", t("slow: 100 Mbit/s or less (dashed)")], ["dotted", t("Wi-Fi (dotted)")],
    ["dashed vpn", t("VPN tunnel (dashed)")], ["solid arrow published", t("published: reachable through the entry (arrow)")],
    ["dotted vlan", t("VLAN not carried (dotted)")],
  ];
  return (
    <Section id="network/legend-box" name={t("Legend")}>
      <Text id="network/legend" name={t("Legend")} value={[...states, ...lines].map(([, word]) => word).join(", ")}>
        <div className="map-legend">
          {states.map(([state, word]) => <span key={state}><i className={`map-fill ${state}`} />{word}</span>)}
          {lines.map(([look, word]) => <span key={word}><i className={`map-line ${look}`} />{word}</span>)}
        </div>
        {roles && <RoleLegend />}
      </Text>
    </Section>
  );
}
