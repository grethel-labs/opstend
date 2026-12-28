// What the public entry says about itself and its publications (/api/public-entry, /api/publications).
import type { Job } from "../../api";
import type { ActionResult } from "../../elements";

export type Entry = {
  workload: string; name: string; host: string; host_name: string; address: string; state: string;
  acme_directory: string; lets_encrypt: boolean; acme_email: string; own_root: boolean; public_addresses: string[];
  image: string; own_image: boolean; caddy_version: string; never_loads?: boolean;
};
export type EntryState = {
  provider: "none" | "managed" | "external";
  entries: Entry[];
  can_add: boolean;
  stale: boolean;
  lingering?: { name: string; entries: string[] }[];
  publications: number;
  hosts: { id: string; name: string; address: string }[];
  default_directory: string;
  default_image: string;
};
export type Seen = {
  checked_at: string | null; addresses: string[]; dns_ok: boolean | null; serving: boolean | null;
  certificate_until: string | null; certificate_issuer: string; requests: number | null; error: string; note?: string; target_reached?: boolean | null;
};

export type Kind = "workload" | "guest" | "host" | "address";
export type Protocol = "http" | "tcp" | "udp";
type EndpointDoc = { kind: Kind; port: number; workload: string | null; service: string | null; guest: string | null; host: string | null; address: string | null; via: string | null };
export type PublicEntryRow = {
  id: string; hostname: string; url?: string; workload_id: string | null; workload_name?: string;
  service: string | null; port: number | null; target: string; proxy_host: string; public: boolean;
  access: string[]; certificate: "acme" | "internal"; state: "live" | "withdrawn"; status: Seen;
  endpoint?: EndpointDoc; protocol?: Protocol; public_port?: number | null; target_name?: string;
  sign_in?: SignInState;
  paths?: PathRule[]; path_groups?: string[]; undecided_paths?: ClosedPath[];
  still_served_by?: string[];
  upstream_https?: boolean; upstream_trust?: { check: string } | null; target_check?: string;
};
/** What a published name does with a path and everything below it. */
export type PathMode = "blocked" | "sign_in" | "open";
export type PathRule = { path: string; mode: PathMode };
/** A path the application's adapter wants closed under a public name. */
export type ClosedPath = { path: string; label: string };
export type Check = { id: string; ok: boolean; text: string; todo: string; blocking: boolean };
export type SignInState = { mode: "none" | "required"; groups: string[] };
export type SignInGroups = { listed: boolean; groups: string[]; provider: string };
type Offered = { service: string; port: number; exposure: string; hostname: string | null; closed_paths?: ClosedPath[] };
export type OfApp = { provider: EntryState["provider"]; is_entry: boolean; ports: Offered[]; publications: PublicEntryRow[] };
export type { Offered };
export type Targets = {
  workloads: { id: string; name: string; state: string; ports: { service: string; port: number; protocol: string; closed_paths?: ClosedPath[] }[] }[];
  guests: { id: string; name: string; kind: string; native_id: string; host: string; host_name: string; state: string; address: string | null }[];
  hosts: { id: string; name: string; address: string }[];
  nodes: { id: string; name: string }[];
};
export type PublishPreset = { kind: Kind; id: string };
/** Prepares the job of a change and opens its preview. */
export type Start = (create: () => Promise<Job>) => Promise<ActionResult>;

// Ports of administration interfaces: open to everyone they need a sign-in or a knowing choice.
export const ADMIN_PORTS = [22, 3389, 5900, 8006, 8443, 9090];
export const isLayer4 = (row: PublicEntryRow) => row.protocol === "tcp" || row.protocol === "udp";
export const words = (text: string) => text.split(/[\s,]+/).filter(Boolean);
