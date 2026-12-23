// What GET /api/network answers, and what a source of it can do.
import type { Device, Insight } from "../../api";
import type { SourceInfo } from "../NetworkSources";

export type Client = { mac: string; name: string | null; ip: string | null; vlan: number | null; device_mac: string | null; port: number | null; wired: boolean; signal_dbm: number | null; sources?: string[] };
export type Net = { id: string; name: string; vlan: number | null; subnet: string | null; purpose: string; isolated: boolean; source?: string; source_id?: string };
export type Rule = { id: string; name: string; action: string; src: string; dst: string; protocol: string; ports: string | null; enabled: boolean; order: number; source?: string; source_id?: string };
export type Forward = { id: string; name: string; protocol: string; interface: string; external_port: string; target: string; target_port: string | null; enabled: boolean; source: string; source_id: string };
export type Tunnel = { id: string; name: string; kind: string; a_host: string; b_host: string; a_name: string; b_name: string; up: boolean | null; source: string; remote: string | null; networks: string[] };
export type NetworkData = {
  devices: Device[]; clients: Client[]; networks: Net[]; firewall: Rule[]; forwards?: Forward[]; insights: Insight[]; tunnels: Tunnel[];
};

/** The names of the sources that report something, for a table column. */
export function sourceNames(sources: SourceInfo[] | null, ids: string[] | undefined) {
  const named = Object.fromEntries((sources ?? []).map((s) => [s.id, `${s.about.label ?? s.type}: ${s.name}`]));
  return (ids ?? []).map((id) => named[id] ?? id).join(", ") || "–";
}

/** Whether a source of the device can make this change. */
export function canDo(sources: SourceInfo[] | null, ids: string[] | undefined, action: string) {
  return (sources ?? []).some((s) => (ids ?? []).includes(s.id) && s.capabilities.includes(action));
}
