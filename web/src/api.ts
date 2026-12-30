// Thin API client: JSON, CSRF header, typed errors and a live event stream.
import type { Lang } from "./languages";
import * as online from "./demo/online";
import { ONLINE_DEMO } from "./mode";

export type Session = {
  user: string | null;
  name?: string;
  role?: "ai" | "viewer" | "operator" | "admin";
  csrf?: string;
  lang?: Lang;
  demo: boolean;
  version: string;
  site?: string;
  source?: "local" | "oidc";
  oidc?: { label: string } | null;
  removed?: boolean;
  /** A self-update restarts this node's service soon: the version, when, when at the
   * latest (running jobs may finish first), and how many running jobs it waits for. */
  restart?: { version: string; at: string; latest?: string; jobs?: number } | null;
  /** Set while this node is cut off from the cluster (island mode). */
  island?: { since: string | null; state_from: string | null } | null;
  /** Set on a machine that only carries out: where the web app that decides runs. */
  managed_by?: string[];
  setup?: boolean;
  joining?: boolean;
  needs_code?: boolean;
  node?: { name: string; address: string };
};

let csrf = "";
export let offline = false;

export function setCsrf(token: string | undefined) {
  csrf = token ?? "";
}

export class ApiError extends Error {
  constructor(public status: number, message: string, public body?: Record<string, unknown>) {
    super(message);
  }
}

/** Asks a person about the job a call only prepared; it resolves once the job has run
 * (`WaitingChange` in components/jobFlow.tsx). */
type AskAbout = (job: Job) => Promise<void>;
let askAbout: AskAbout | null = null;
export function onWaitingChange(ask: AskAbout): () => void {
  askAbout = ask;
  return () => {
    if (askAbout === ask) askAbout = null;
  };
}

/** For a call that answers with the job itself: resolves as for a `202`, once it has run. */
export const waitForApproval = (job: Job): Promise<void> => {
  const outcome = askAbout?.(job) ?? Promise.resolve();
  jobWatchers.forEach((watch) => watch(outcome));
  return outcome;
};

/** The job was not decided or is not over yet: it waits under Jobs and holds what was sent. Any
 * other failure of `waitForApproval` means that the job did not take it. */
export class StillWaiting extends Error {}

type JobWatcher = (outcome: Promise<void>) => void;
const jobWatchers = new Set<JobWatcher>();
/** Be told of every job a person is asked about from now on. Returns how to stop. */
export function watchJobs(watch: JobWatcher): () => void {
  jobWatchers.add(watch);
  return () => {
    jobWatchers.delete(watch);
  };
}

/** For a call that says what it is doing while it runs (`application/x-ndjson`): `onLine` gets
 * each line before the answer; `signal` stops it, and the server then stops working. */
export type Live = { onLine: (line: Record<string, unknown>) => void; signal: AbortSignal };

/** The answer at the end of such lines. A refusal among them is an `ApiError` as ever; lines
 * that end without one mean the connection broke off. */
async function answerAmongLines<T>(stream: ReadableStream<Uint8Array>, onLine: Live["onLine"]): Promise<T> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let rest = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) throw new TypeError("the answer ended early");
    const lines = (rest + decoder.decode(value, { stream: true })).split("\n");
    rest = lines.pop() ?? "";
    for (const text of lines) {
      const line = JSON.parse(text) as Record<string, unknown>;
      if (line.type === "answer") return line as T;
      if (line.type === "error") throw new ApiError(Number(line.status), String(line.detail));
      onLine(line);
    }
  }
}

async function request<T>(method: string, path: string, body?: unknown, held?: Held, live?: Live): Promise<T> {
  if (ONLINE_DEMO) {
    const found = await online.answer(method, path, body);
    const data = structuredClone(found.body) as { detail?: string } | null;
    if (found.status >= 400) throw new ApiError(found.status, data?.detail ?? "", data ?? undefined);
    return data as T;
  }
  const headers: Record<string, string> = { accept: live ? "application/x-ndjson" : "application/json" };
  if (body !== undefined) headers["content-type"] = "application/json";
  if (held?.tag) headers["if-none-match"] = held.tag;
  if (method !== "GET") headers["x-csrf-token"] = csrf;
  const res = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
    // Nothing of an answer goes into the browser's HTTP cache on disk, where it would
    // outlast the session. The offline copy is the service worker's, and ends with it.
    cache: "no-store",
    signal: live?.signal,
  });
  offline = res.headers.get("x-opstend-offline") === "1";
  if (held) {
    if (res.status === 304) return UNCHANGED as T;
    held.tag = res.headers.get("etag");
  }
  if (live && res.ok && res.body && res.headers.get("content-type")?.startsWith("application/x-ndjson")) {
    return answerAmongLines<T>(res.body, live.onLine);
  }
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const detail = data?.detail;
    // Invalid fields come as a list: name them instead of showing "Unprocessable Content".
    const invalid = Array.isArray(detail)
      ? detail.map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg ?? ""}`).join("; ")
      : "";
    throw new ApiError(res.status, typeof detail === "string" ? detail : invalid || res.statusText, data ?? undefined);
  }
  // Settings change by a job: the caller goes on once it has run, with what holds then.
  const job = res.headers.get("location");
  if (res.status === 202 && job?.startsWith("/api/jobs/") && askAbout) {
    await waitForApproval((await request<{ job: Job }>("GET", job)).job);
    const now = res.headers.get("content-location");
    if (now) return request<T>("GET", now);
  }
  return data as T;
}

/** The answer the caller already has, by its `ETag` (RFC 9110). */
export type Held = { tag: string | null };

/** What `getUnlessHeld` gives when the server says the held answer is still the answer. */
export const UNCHANGED = Symbol("unchanged");

export const api = {
  get: <T,>(path: string) => request<T>("GET", path),
  /** GET that names the answer already held. On a new answer `held` takes its tag. */
  getUnlessHeld: <T,>(path: string, held: Held) => request<T | typeof UNCHANGED>("GET", path, undefined, held),
  post: <T,>(path: string, body: unknown = {}, live?: Live) => request<T>("POST", path, body, undefined, live),
  put: <T,>(path: string, body: unknown) => request<T>("PUT", path, body),
  del: <T,>(path: string, body?: unknown) => request<T>("DELETE", path, body),
};

type Listener = (event: { type: string; [key: string]: unknown }) => void;
const listeners = new Set<Listener>();
let source: EventSource | null = null;

export function onLive(listener: Listener): () => void {
  listeners.add(listener);
  if (ONLINE_DEMO) online.connect((event) => listeners.forEach((l) => l(event)));
  else if (!source) {
    source = new EventSource("/api/stream");
    source.onmessage = (msg) => {
      try {
        const event = JSON.parse(msg.data);
        listeners.forEach((l) => l(event));
      } catch {
        /* ignore malformed events */
      }
    };
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && source) {
      source.close();
      source = null;
    }
  };
}

// --- shared types -------------------------------------------------------------

export type Health = "ok" | "warning" | "critical" | "unknown" | "maintenance";
export type Usage = { cpu_pct: number | null; memory_mb: number | null; disk_gb: number | null };
export type Resources = { cpu_cores: number; memory_mb: number; disk_gb: number; gpu: number };
export type Observed = { source: string; observed_at: string; max_age_s: number } | null;

export type Host = {
  id: string; name: string; platform: "proxmox" | "linux" | "unifi"; address: string; site: string;
  os: string; version: string; health: Health; capacity: Resources; usage: Usage; observed: Observed;
  tags: string[]; guests?: number; running?: number; updates?: number; stale?: boolean;
  update_problem?: "" | "tools" | "refresh" | "list" | "sandbox" | "fetching";
  // apt: what installing all waiting updates would remove; such an update needs a person
  update_removes?: string[];
  hostname?: string; // the machine's own name when it is shown under its node's name
  // A Proxmox server OpsTend runs on is one machine: platform "linux", plus what Proxmox says.
  aliases?: string[];
  proxmox?: { id: string; cluster: string | null; version: string; health: Health; capacity: Resources; usage: Usage } | null;
  facts?: { proxmox?: string | null } | null;
};

/** Whether a host is a Proxmox VE server (alone, or one that OpsTend also runs on). */
export const isProxmox = (h: Pick<Host, "platform" | "proxmox">) => h.platform === "proxmox" || !!h.proxmox;

/** "Proxmox VE 9.3.1" or "Linux": what kind of machine this is. */
export function platformLabel(h: Host): string {
  if (!isProxmox(h)) return "Linux";
  const v = h.platform === "proxmox" ? h.version : h.proxmox?.version || h.facts?.proxmox || "";
  return v ? `Proxmox VE ${v}` : "Proxmox VE";
}

export type Nic = { name: string; mac: string | null; bridge: string | null; vlan: number | null; ips: string[]; firewall: boolean };

export type Guest = {
  id: string; host_id: string; kind: "vm" | "lxc" | "container"; native_id: string; name: string;
  state: "running" | "stopped" | "paused" | "unknown"; capacity: Resources; usage: Usage; nics: Nic[];
  snapshots: { name: string; created_at: string | null; description: string }[]; template: boolean;
  tags: string[]; image: string | null; uptime_s: number | null; observed: Observed;
  host_name?: string; platform?: string; capabilities?: string[];
  hypervisor?: string | null; // the Proxmox node it runs on, where that node is also a Linux host
};

export type Step = { action: string; params: Record<string, unknown>; title: string; state: string; effect: string; error: string | null; output?: Record<string, unknown>; started_at: string | null; finished_at: string | null };

export type Job = {
  id: string; title: string; category: string; target: string; reason: string; requested_by: string;
  state: string; steps: Step[]; fingerprint: string; approved_by: string | null; moved_by?: string | null; drafted_by?: string; created_at: string;
  updated_at: string; not_before: string | null; message: string;
};

export type Port = {
  index: number; name: string; up: boolean; speed_mbps: number | null; max_speed_mbps: number | null;
  full_duplex: boolean; poe_watts: number | null; poe_enabled: boolean; native_vlan: number | null;
  tagged_vlans: number[]; profile: string | null; rx_errors: number; tx_errors: number;
  lldp: { chassis: string; port: string; name: string | null } | null; is_uplink: boolean;
};

export type Device = {
  id: string; name: string; kind: "gateway" | "switch" | "ap" | "other"; mac: string; model: string;
  address: string | null; firmware: string; upgrade_to: string | null; health: Health; ports: Port[];
  uplink_mac: string | null; uplink_port: number | null; poe_budget_watts: number | null; site: string;
  sources?: string[];
};

export type Insight = {
  id: string; code: string; severity: "low" | "medium" | "high" | "critical"; title: string;
  detail: string; objects: string[]; fix: { summary: string; action: string; unavailable?: string } | null; tags: string[];
};

export type Finding = {
  id: string; target: string; kind: string; severity: "low" | "medium" | "high" | "critical"; title: string;
  detail: string; cve: string | null; package: string | null; installed: string | null; fixed: string | null;
  kev: boolean; epss: number | null; exposed: boolean; recommendation: string | null; action?: string; other_action?: string;
  first_seen: string; resolved_at: string | null;
};

export type Service = {
  id: string; name: string; description: string; guest_id: string | null; health: Health;
  endpoints: string[]; core: boolean; version: string | null; exposed: boolean;
  guest?: Guest | null; host_name?: string | null; workload_id?: string | null; detail?: string; };

export type AuditEntry = { seq: number; at: string; actor: string; action: string; target: string; job_id: string | null; outcome: string; detail: Record<string, unknown> };

export type IslandEntry = {
  seq: number; at: string; kind: string; text: string; workload?: string; name?: string; by?: string;
  ok?: boolean; count?: number; node?: string; node_name?: string;
};

export type IslandStatus = {
  active: boolean; since: string | null; state_from: string | null; until: string | null; waiting: number;
  rules_known: boolean; kill_switch: boolean; restarts: boolean; backups: boolean; dropped: number;
  node: { id: string; name: string };
  apps: { id: string; name: string; checks: string[]; backups: { id: string; at: string; bytes: number }[] }[];
  journal: IslandEntry[]; history: IslandEntry[];
};
