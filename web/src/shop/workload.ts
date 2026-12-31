// What the server says about an adapter and an application, for the pages that install and show one.
import { type ActionSpec, type CheckSpec } from "../components/AppControls";
import { type Role } from "../components/ServiceRole";
import { type BuiltRecord, type SourceBuildSpec } from "../components/SourceBuild";

type Port = { container: number; protocol: string; exposure: "internal" | "lan" | "public"; hostname: string | null };
type Svc = { name: string; image: string | null; ports: Port[]; volumes: { name: string; path: string; backup: boolean }[]; cpus: number; memory_mb: number };
type Setting = { name: string; label: string; type: "string" | "number" | "boolean" | "secret" | "select"; default: unknown; required: boolean; help: string; options: string[]; generate?: boolean; template?: string | null };
export type DeviceReq = { kind: "gpu" | "usb" | "display" | "serial" | "audio"; selector: string; optional: boolean; reason: string };
export type Network = { egress: "none" | "allowlist" | "internet"; egress_hosts: string[]; lan?: boolean };
export type Connection = { to_workload: string; to_service: string; port: number; reason: string };
export type Adapter = {
  id: string; name: string; version: string; description: string; category: string; status: string; homepage: string | null;
  services: Svc[]; settings: Setting[]; resources: { cpus: number; memory_mb: number; storage_gb: number };
  devices: DeviceReq[]; network: Network; architectures: string[]; notes: string[]; installed?: boolean; provides?: string[]; origin: string | null; actions?: ActionSpec[];
  tests?: unknown[];
  build?: SourceBuildSpec | null; built?: BuiltRecord[];
  requires?: { devices?: DeviceReq[] };
  // A new version of an approved adapter that waits for its sandbox and approval: its
  // version and state in the catalog list, the whole adapter in the catalog entry.
  pending?: (Partial<Adapter> & { version: string; status: string }) | null;
};

/** Every device an adapter names: its own, and what it or one of its parts requires. */
export function devicesOf(a: Adapter): DeviceReq[] {
  const parts = a.services as { requires?: { devices?: DeviceReq[] } }[];
  return [...a.devices, ...(a.requires?.devices ?? []), ...parts.flatMap((p) => p.requires?.devices ?? [])]
    .map((d) => ({ kind: d.kind, selector: d.selector ?? "", optional: d.optional ?? false, reason: d.reason ?? "" }));
}
type Test = CheckSpec & { ok?: boolean; detail?: string };
export type Workload = {
  closed_off?: Record<string, unknown> | null;
  host_ports?: Record<string, number>; // beside the public entry: "80/tcp" -> the port on the host
  id: string; name: string; adapter: string | null; environment: "production" | "sandbox"; state: string; host_id: string | null;
  services: Svc[]; settings: Record<string, unknown>; secrets: Record<string, string>; resources: { cpus: number; memory_mb: number; storage_gb: number };
  memory?: Record<string, number>; // limits a person chose
  devices: DeviceReq[]; network: Network; connections: Connection[]; expires_at: string | null; started_at?: string | null; sandbox_of: string | null;
  tests: Test[]; created_by: string; message: string; address: string | null; host_name?: string; isolation?: Line[]; host_down?: boolean; role?: Role;
};
export type Line = { ok: boolean; text: string };
export type Candidate = { host_id: string; name: string; fits: boolean; reasons: string[]; free_cpu: number; free_memory_mb: number; devices: string[]; checks?: { outcome: string }[] };
export type Preview = { workload: Workload; candidates: Candidate[]; host: string | null; isolation: Line[]; steps: string[]; problems: string[]; runtimes?: Record<string, string>; runtime?: string; own_gateway?: string[]; kept?: { since: string | null; host: string; version: string | null; machine: string }; lost?: { machine: string; can_take: boolean }; containers?: { runtime?: string; settings: boolean; firewall: boolean } | null };
