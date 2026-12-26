// What comes into an application and where it may go, for its drawing: the same on the
// application's page and when it is installed.
import type { useT } from "../lib";
import type { Workload } from "./workload";

export function paths(t: ReturnType<typeof useT>, w: Workload) {
  const ports = w.services.flatMap((s) => s.ports.filter((p) => p.exposure !== "internal"));
  const from = ports.some((p) => p.exposure === "public") ? t("Internet") : ports.length > 0 ? t("Local network") : t("Nobody from outside");
  const hosts = w.network.egress_hosts;
  const out = [
    w.network.egress === "internet" ? (w.network.lan ? `${t("Internet")}, ${t("Local network")}` : t("Internet"))
      : w.network.egress === "allowlist" ? `${hosts.slice(0, 3).join(", ")}${hosts.length > 3 ? " …" : ""}` || t("Selected hosts") : t("No internet"),
    ...w.connections.map((c) => `${c.to_workload}/${c.to_service}:${c.port}`),
  ];
  // The port people come in on: the host's, where it is not the application's own.
  const by = ports.map((p) => `${w.host_ports?.[`${p.container}/${p.protocol}`] ?? p.container}/${p.protocol}`).join(", ");
  // Read aloud in place of the drawing: nothing open is a sentence of its own.
  const closedOut = w.network.egress === "none" && w.connections.length === 0;
  const label = [
    ports.length > 0 ? t("In from {from}{ports}.", { from, ports: ` (${by})` }) : t("Nothing comes in from outside."),
    closedOut ? t("Nothing goes out.") : t("Out to {to}.", { to: out.join(", ") }),
  ].join(" ");
  const stages = [
    { things: [{ key: "from", name: from }] },
    { by: by || undefined, things: [{ key: "app", name: w.name }] },
    { by: w.network.egress === "allowlist" ? t("Outbound proxy") : undefined, things: out.map((name, i) => ({ key: i === 0 ? "egress" : name, name })) },
  ];
  return { ports, stages, label };
}
