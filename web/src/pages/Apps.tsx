import { useEffect, useMemo, useState } from "react";
import { RunCatalogTrial } from "../components/RunCatalogTrial";
import { api, ApiError, type Job } from "../api";
import { Diagram } from "../components/Diagram";
import { Icon } from "../components/Icon";
import { type ActionSpec, type CheckSpec } from "../components/AppControls";
import { ReadAgain } from "../components/ReadAgain";
import { type Role } from "../components/ServiceRole";
import { SourceBuildCard, type BuiltRecord, type SourceBuildSpec } from "../components/SourceBuild";
import { shopPath } from "../shop/routes";
import { defaultBindings, fromSubscription, InstallBindings, subscribedServices } from "../config/InstallBindings";
import { InstallBindingsSummary } from "../config/InstallBindingsSummary";
import type { Subscriptions } from "../subscriptions/model";
import { Card, Empty, Loading, useJobFlow } from "../components/ui";
import { href, useCan, useData, useRoute, useSession, useT } from "../lib";

// --- types --------------------------------------------------------------------------------

type Port = { container: number; protocol: string; exposure: "internal" | "lan" | "public"; hostname: string | null };
type Svc = { name: string; image: string | null; ports: Port[]; volumes: { name: string; path: string; backup: boolean }[]; cpus: number; memory_mb: number };
type Setting = { name: string; label: string; type: "string" | "number" | "boolean" | "secret" | "select"; default: unknown; required: boolean; help: string; options: string[]; generate?: boolean; template?: string | null };
type DeviceReq = { kind: "gpu" | "usb" | "display" | "serial" | "audio"; selector: string; optional: boolean; reason: string };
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
function devicesOf(a: Adapter): DeviceReq[] {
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
  devices: DeviceReq[]; network: Network; connections: Connection[]; expires_at: string | null; started_at?: string | null; sandbox_of: string | null;
  tests: Test[]; created_by: string; message: string; address: string | null; host_name?: string; isolation?: Line[]; host_down?: boolean; role?: Role;
};
export type Line = { ok: boolean; text: string };
type Candidate = { host_id: string; name: string; fits: boolean; reasons: string[]; free_cpu: number; free_memory_mb: number; devices: string[]; checks?: { outcome: string }[] };
type Preview = { workload: Workload; candidates: Candidate[]; host: string | null; isolation: Line[]; steps: string[]; problems: string[]; runtimes?: Record<string, string>; runtime?: string };

const RUNTIME_NAMES: Record<string, string> = { podman: "Container on the host (Podman)", "proxmox-lxc": "Proxmox container" };
const RUNTIME_HELP: Record<string, string> = { podman: "Runs next to the other applications on the host.", "proxmox-lxc": "Its own Proxmox container for each part, with its own network address." };


function Checklist({ lines }: { lines: Line[] }) {
  return (
    <ul className="checklist">
      {lines.map((l, i) => (
        <li key={i}><span className={l.ok ? "yes" : "attn"}>{l.ok ? "✓" : "!"}</span><span>{l.text}</span></li>
      ))}
    </ul>
  );
}

/** PlantUML of a workload's isolation: entry, services, outbound path and connections. */
function isolationSource(w: Workload, labels: { internet: string; lan: string; you: string; proxy: string }) {
  const safe = (s: string) => s.replace(/[^A-Za-z0-9_]/g, "_");
  const lines = ["@startuml", "left to right direction"];
  const exposed = w.services.some((s) => s.ports.some((p) => p.exposure !== "internal"));
  if (exposed) lines.push(`actor "${labels.lan}" as lan`);
  lines.push(`package "${w.name}" as wl {`);
  for (const s of w.services) lines.push(`  component "${s.name}" as svc_${safe(s.name)}`);
  if (w.network.egress === "allowlist") lines.push(`  rectangle "${labels.proxy}" as proxy`);
  lines.push("}");
  if (w.network.egress !== "none") lines.push(`cloud "${labels.internet}" as inet`);
  for (const s of w.services) {
    for (const p of s.ports) {
      if (p.exposure !== "internal") lines.push(`lan --> svc_${safe(s.name)} : "${p.container}/${p.protocol}"`);
    }
  }
  if (w.network.egress === "internet") lines.push(`wl --> inet`);
  if (w.network.egress === "internet" && w.network.lan) lines.push(`node "${labels.lan}" as home`, `wl --> home`);
  if (w.network.egress === "allowlist") {
    for (const s of w.services) lines.push(`svc_${safe(s.name)} --> proxy`);
    lines.push(`proxy --> inet : "${w.network.egress_hosts.slice(0, 3).join(", ")}${w.network.egress_hosts.length > 3 ? " …" : ""}"`);
  }
  for (const c of w.connections) {
    lines.push(`node "${c.to_workload}/${c.to_service}" as c_${safe(c.to_workload + c.to_service)}`);
    lines.push(`wl --> c_${safe(c.to_workload + c.to_service)} : "${c.port}"`);
  }
  lines.push("@enduml");
  return lines.join("\n");
}

// --- install wizard ---------------------------------------------------------------------------------

/** The wizard has the steps settings, where and how, check (and the variant step before them when the
 * program has several variants): resources, devices and network sit under "Advanced" in the settings.
 * `onVariant` goes back to the variant step. */
export type ShopInstall = { hasVariant: boolean; onVariant: () => void };

export function InstallWizard({ adapterId, shop }: { adapterId: string; shop?: ShopInstall }) {
  const t = useT();
  const { session } = useSession();
  const canAct = useCan("operator");
  const { params } = useRoute();
  const assessment = params.get("assessment");
  const assessedHost = assessment ? params.get("host") : null;
  // `?pending=1`: the new version that waits beside the approved one, in a sandbox.
  const wantsPending = params.get("pending") === "1";
  const { data: entry, reload: reloadAdapter } = useData<Adapter>(`/api/catalog/${encodeURIComponent(adapterId)}`, []);
  const adapter = (wantsPending ? entry?.pending : entry) as Adapter | null | undefined;
  const { data: existing } = useData<Workload[]>("/api/workloads", []);
  // Settings taken from a subscription: which entry each service uses (`subscriptions` of the request).
  const services = useMemo(() => subscribedServices(adapter?.settings ?? []), [adapter]);
  const { data: subs, error: subsError } = useData<Subscriptions>(services.size ? "/api/subscriptions" : null, []);
  const [bindings, setBindings] = useState<Record<string, string> | null>(null);
  const ids = ["settings", "where", "check"];
  const [step, setStep] = useState(0);
  const cur = ids[step];
  const [id, setId] = useState(adapterId);
  const [name, setName] = useState("");
  const [settings, setSettings] = useState<Record<string, unknown>>({});
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [resources, setResources] = useState({ cpus: 1, memory_mb: 512, storage_gb: 5 });
  const [devices, setDevices] = useState<DeviceReq[]>([]);
  const [network, setNetwork] = useState<Network>({ egress: "none", egress_hosts: [] });
  const [connections, setConnections] = useState<Connection[]>([]);
  const [environment, setEnvironment] = useState<"sandbox" | "production">("sandbox");
  const [host, setHost] = useState<string | null>(assessedHost);
  const [runtime, setRuntime] = useState<string | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [read, setRead] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const flow = useJobFlow();

  useEffect(() => {
    if (!adapter) return;
    setName(adapter.name);
    setResources(adapter.resources);
    setDevices(devicesOf(adapter).filter((d) => !d.optional));
    setNetwork(adapter.network);
    setSettings(Object.fromEntries(adapter.settings.filter((s) => s.type !== "secret" && s.default != null).map((s) => [s.name, s.default])));
    if (!["curated", "approved"].includes(adapter.status)) setEnvironment("sandbox");
  }, [adapter]);
  // The household's entry where there is one, else typed in; once the list is read. When it cannot
  // be read, everything is typed in, and the page says why.
  useEffect(() => {
    if (bindings === null && services.size && (subs !== null || subsError !== null)) setBindings(defaultBindings([...services.keys()], subs));
  }, [services, subs, subsError, bindings]);
  const bound = useMemo(() => bindings ?? {}, [bindings]); // one object while unchanged: `request` feeds the preview

  const request = useMemo(() => {
    // What comes from a subscription is not sent typed: the server refuses both at once.
    const taken = new Set((adapter?.settings ?? []).filter((s) => fromSubscription(s, bound)).map((s) => s.name));
    const keep = <V,>(values: Record<string, V>) => Object.fromEntries(Object.entries(values).filter(([k]) => !taken.has(k)));
    return {
      adapter: adapterId, id, name, settings: keep(settings), secrets: keep(secrets), resources, devices, network, connections, environment, host, assessment, pending: wantsPending, runtime,
      ...(services.size && subs ? { subscriptions: bound } : {}),
    };
  }, [adapterId, adapter, id, name, settings, secrets, resources, devices, network, connections, environment, host, assessment, wantsPending, runtime, services, subs, bound]);

  useEffect(() => {
    if (step < ids.indexOf("where")) return;
    const timer = window.setTimeout(() => {
      api.post<Preview>("/api/workloads/preview", { ...request, secrets: {} }).then((p) => { setPreview(p); setError(null); }, (e) => { setPreview(null); setError(String(e.message)); });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [request, step, read]);

  if (entry && wantsPending && !entry.pending) return <Card><Empty>{t("No new version of this adapter waits for approval.")}</Empty></Card>;
  if (!adapter) return <Loading />;
  const ready = ["curated", "approved"].includes(adapter.status);
  const names: Record<string, string> = { settings: t("Settings"), where: t("Where and how"), check: t("Check") };
  const steps = [...(shop?.hasVariant ? [t("Variant")] : []), ...ids.map((x) => names[x])];
  const lead = shop?.hasVariant ? 1 : 0;
  const typed = adapter.settings.filter((s) => !fromSubscription(s, bound));
  const missingSecret = typed.some((s) => s.type === "secret" && s.required && !s.generate && !s.template && !secrets[s.name]);
  const missingValue = typed.some((s) => s.type !== "secret" && s.type !== "boolean" && s.required && !s.generate && !s.template && String(settings[s.name] ?? "").trim() === "");
  const waitsForBindings = services.size > 0 && bindings === null;
  const idOk = /^[a-z0-9][a-z0-9-]{0,30}$/.test(id) && !(existing ?? []).some((w) => w.id === id);
  const sandboxTaken = (existing ?? []).some((w) => w.id === `${id}-sbx`);

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href(shopPath())}>{t("Applications")}</a></div>
          <h1>{t("Install {name}", { name: adapter.name })}</h1>
          <p className="muted">{adapter.description}</p>
        </div>
        {canAct && !session.demo && ready && !adapter.build && <RunCatalogTrial adapterId={adapterId} canTrial={!!adapter.tests?.length} />}
      </div>
      <div className="steps-bar" role="list">
        {steps.map((s, i) => <span key={s} role="listitem" aria-current={i === step + lead ? "step" : undefined} className={i < step + lead ? "done" : ""}>{i + 1}. {s}</span>)}
      </div>
      {wantsPending && entry && <div className="banner">{t("Version {version} waits for approval and runs only in a sandbox. Applications keep version {approved} until it is approved and they are updated.", { version: adapter.version, approved: entry.version })}</div>}
      {adapter.notes.map((n) => <div key={n} className="banner">{n}</div>)}
      {assessment && <div className="banner"><a href={href(`/jobs/${encodeURIComponent(assessment)}`)}>{t("Install the exact images from assessment {id}.", { id: assessment })}</a></div>}

      {cur === "settings" && (
        <Card title={t("Settings")}>
          <div className="grid cols-2">
            <label className="lbl">{t("Name")}<input className="field" name="app-name" value={name} onChange={(e) => setName(e.target.value)} /></label>
            <label className="lbl">{t("Short name")}<span className="help">{t("Lowercase letters, digits and dashes; used for containers and networks.")}</span>
              <input className="field" name="app-id" value={id} onChange={(e) => setId(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-"))} aria-invalid={!idOk} /></label>
            {typed.filter((s) => !s.template).map((s) => (
              <label key={s.name} className="lbl">{s.label}{s.required && !s.generate && " *"}
                {s.help && <span className="help">{s.help}</span>}
                {s.type === "secret" ? (
                  <><input className="field" type="password" autoComplete="new-password" value={secrets[s.name] ?? ""} onChange={(e) => setSecrets({ ...secrets, [s.name]: e.target.value })} />
                    <span className="help">{s.generate ? t("Leave empty and OpsTend makes up a strong one. Kept in OpenBao.") : t("Kept in OpenBao; never shown again or written to jobs.")}</span></>
                ) : s.type === "boolean" ? (
                  <input type="checkbox" name={`setting-${s.name}`} checked={Boolean(settings[s.name])} onChange={(e) => setSettings({ ...settings, [s.name]: e.target.checked })} />
                ) : s.type === "select" ? (
                  <select className="field" name={`setting-${s.name}`} value={String(settings[s.name] ?? "")} onChange={(e) => setSettings({ ...settings, [s.name]: e.target.value })}>{s.options.map((o) => <option key={o}>{o}</option>)}</select>
                ) : (
                  <input className="field" name={`setting-${s.name}`} value={String(settings[s.name] ?? "")} onChange={(e) => setSettings({ ...settings, [s.name]: e.target.value })} />
                )}
              </label>
            ))}
          </div>
          {services.size > 0 && bindings && subs && <InstallBindings services={services} subs={subs} bindings={bindings} onBind={(service, holder) => setBindings({ ...bindings, [service]: holder })} />}
          {services.size > 0 && subsError && <div className="banner warn small" data-testid="install-bindings-error">{t("The subscriptions cannot be read now ({error}); type the values in.", { error: subsError })}</div>}
          {(missingSecret || missingValue) && <p className="small muted" data-testid="required-hint">{t("Fill in the fields marked * to go on.")}</p>}
        </Card>
      )}


      {cur === "settings" && (
        <details className="card advanced" data-testid="advanced">
          <summary><b>{t("Advanced")}</b> <span className="muted small">{t("Resources, devices and network are filled in from the adapter.")}</span></summary>
          <Card title={t("Resources and devices")} sub={t("Limits protect the other applications on the same host.")}>
          <div className="grid cols-3">
            <label className="lbl">CPU<input className="field" name="cpus" type="number" min={0.1} step={0.25} value={resources.cpus} onChange={(e) => setResources({ ...resources, cpus: Number(e.target.value) })} /></label>
            <label className="lbl">{t("Memory (MB)")}<input className="field" name="memory_mb" type="number" min={32} step={64} value={resources.memory_mb} onChange={(e) => setResources({ ...resources, memory_mb: Number(e.target.value) })} /></label>
            <label className="lbl">{t("Storage (GB)")}<input className="field" name="storage_gb" type="number" min={1} value={resources.storage_gb} onChange={(e) => setResources({ ...resources, storage_gb: Number(e.target.value) })} /></label>
          </div>
          <h3 style={{ marginTop: 16 }}>{t("Devices")}</h3>
          <p className="muted small">{t("A device gives the application direct hardware access. Only add what it needs.")}</p>
          <div className="grid cols-2">
            {(["gpu", "usb", "display", "serial", "audio"] as const).map((kind) => {
              const offered = devicesOf(adapter).find((d) => d.kind === kind);
              const on = devices.some((d) => d.kind === kind);
              return (
                <label key={kind} className="choice">
                  <input type="checkbox" checked={on} onChange={(e) => setDevices(e.target.checked ? [...devices, { kind, selector: offered?.selector ?? "", optional: false, reason: offered?.reason ?? "" }] : devices.filter((d) => d.kind !== kind))} />
                  <span><b>{{ gpu: t("Graphics card"), usb: t("USB device"), display: t("Display output (HDMI/DP)"), serial: t("Serial port"), audio: t("Audio") }[kind]}</b>
                    <span className="small muted">{offered?.reason || { gpu: t("Video transcoding, AI models"), usb: t("Zigbee stick, scanner, dongle"), display: t("Show a dashboard on a screen"), serial: t("Meters and controllers"), audio: t("Speakers and microphones") }[kind]}</span>
                    {on && kind === "usb" && <input className="field" style={{ marginTop: 6 }} placeholder={t("vendor:product, e.g. 10c4:ea60")} value={devices.find((d) => d.kind === "usb")?.selector ?? ""} onChange={(e) => setDevices(devices.map((d) => d.kind === "usb" ? { ...d, selector: e.target.value } : d))} />}
                  </span>
                </label>
              );
            })}
          </div>
        </Card>
          <NetworkEditor network={network} setNetwork={setNetwork} connections={connections} setConnections={setConnections} self={id} />
          {adapter.build && <SourceBuildCard adapterId={adapter.id} build={adapter.build} built={adapter.built ?? []} onSaved={reloadAdapter} />}
        </details>
      )}

      {cur === "where" && (
        <div className="grid cols-2">
          <Card title={t("How")}>
            <div className="stack">
              <label className="choice"><input type="radio" name="env" checked={environment === "sandbox"} onChange={() => setEnvironment("sandbox")} />
                <span><b>{t("Test in a sandbox first (recommended)")}</b><span className="small muted">{t("No internet, no real data, removed automatically after a few hours. Take it into operation when the checks pass.")}</span></span></label>
              {environment === "sandbox" && sandboxTaken && <div className="banner warn small">{t("A sandbox {name} exists already. Remove or discard it under Sandboxes, or go back and choose another short name.", { name: `${id}-sbx` })}</div>}
              <label className="choice"><input type="radio" name="env" checked={environment === "production"} disabled={!ready} onChange={() => setEnvironment("production")} />
                <span><b>{t("Install for operation")}</b><span className="small muted">{ready ? t("Uses the network rules from the previous step.") : t("Available after the adapter passed a sandbox and an administrator approved it.")}</span></span></label>
            </div>
          </Card>
          {preview?.runtimes && Object.keys(preview.runtimes).length > 1 && (
            <Card title={t("Runs as")}>
              <div className="stack">
                {Object.entries(preview.runtimes).map(([key, why]) => (
                  <label key={key} className="choice"><input type="radio" name="runtime" disabled={!!why} checked={(runtime ?? (preview.runtime || "podman")) === key} onChange={() => setRuntime(key)} />
                    <span><b>{RUNTIME_NAMES[key] ? t(RUNTIME_NAMES[key]) : key}</b><span className="small muted">{why || (RUNTIME_HELP[key] ? t(RUNTIME_HELP[key]) : "")}</span></span></label>
                ))}
              </div>
            </Card>
          )}
          <Card title={t("Where")} sub={t("Hosts are ranked by free resources and requested devices.")} flush>
            {!preview ? (error ? <div className="banner warn small" role="alert" data-testid="preview-refused">{error}</div> : <Loading />) : preview.candidates.map((c) => (
              <label key={c.host_id} className="item" style={{ cursor: c.fits ? "pointer" : "default", opacity: c.fits ? 1 : 0.6 }}>
                <div className="row between">
                  <span className="row"><input type="radio" name="host" disabled={!c.fits || (assessedHost !== null && c.host_id !== assessedHost)} checked={(host ?? preview.host) === c.host_id} onChange={() => setHost(c.host_id)} /><b>{c.name}</b></span>
                  <span className="small muted">{c.free_cpu} CPU · {Math.round(c.free_memory_mb / 1024 * 10) / 10} GB {t("free")}</span>
                </div>
                {c.devices.length > 0 && <span className="small">{c.devices.join(", ")}</span>}
                {!c.fits && <span className="small muted">{c.reasons.join("; ")}</span>}
              </label>
            ))}
            {preview && <ReadAgain candidates={preview.candidates} onRead={() => setRead((n) => n + 1)} />}
          </Card>
        </div>
      )}

      {cur === "check" && preview && (
        <div className="grid split">
          <div className="grid">
            <Card title={t("Isolation")}><Diagram source={isolationSource(preview.workload, { internet: t("Internet"), lan: t("Local network"), you: t("You"), proxy: t("Outbound proxy") })} ratio={2} label={t("Network of {name}", { name })} /></Card>
            <Card title={t("What OpsTend will do")}><ol className="steps">{preview.steps.map((s, i) => <li key={i}><span className="dot">{i + 1}</span><div>{s}</div></li>)}</ol></Card>
            {services.size > 0 && <InstallBindingsSummary services={services} subs={subs ?? null} bindings={bound} />}
          </div>
          <Card title={t("Check")}>
            <Checklist lines={preview.isolation} />
            {preview.problems.map((p) => <div key={p} className="banner warn" style={{ marginTop: 8 }}>{p}</div>)}
          </Card>
        </div>
      )}

      {error && <div className="banner warn">{error}</div>}
      <div className="row between">
        <button className="btn" disabled={step === 0 && !shop?.hasVariant} onClick={() => (step === 0 ? shop?.onVariant() : setStep((s) => Math.max(0, s - 1)))}>{t("Back")}</button>
        {step < ids.length - 1 ? (
          <button className="btn primary" disabled={(cur === "settings" && (!idOk || missingSecret || missingValue || !name || waitsForBindings)) || (cur === "where" && environment === "sandbox" && sandboxTaken)} onClick={() => setStep((s) => Math.min(ids.length - 1, s + 1))}>{t("Next")}</button>
        ) : (
          <button className="btn primary" disabled={!preview?.host} onClick={() => flow.start(() => api.post<Job>("/api/workloads", request).catch((e: unknown) => {
            // A binding refused (403), a typed value for a bound setting (422), a source not readable (503).
            if (e instanceof ApiError && [403, 422, 503].includes(e.status)) throw new Error(`${e.message} ${t("Nothing was installed.")}`);
            throw e;
          }))}>
            {environment === "sandbox" ? t("Start the sandbox") : t("Install")}
          </button>
        )}
      </div>
      {flow.dialog}
    </>
  );
}

export function NetworkEditor({ network, setNetwork, connections, setConnections, self }: {
  network: Network; setNetwork: (n: Network) => void; connections: Connection[]; setConnections: (c: Connection[]) => void; self: string;
}) {
  const t = useT();
  const { data: workloads } = useData<Workload[]>("/api/workloads", []);
  const [hostText, setHostText] = useState(network.egress_hosts.join("\n"));
  useEffect(() => setHostText(network.egress_hosts.join("\n")), [network.egress]);
  const targets = (workloads ?? []).filter((w) => w.id !== self && w.environment === "production");
  return (
    <div className="grid cols-2">
      <Card title={t("Outbound")} sub={t("What the application may reach on the internet.")}>
        <div className="stack">
          {([["none", t("Nothing"), t("Safest. Updates come through OpsTend.")],
             ["allowlist", t("Only selected hosts"), t("Through a proxy that allows exactly these names.")],
             ["internet", t("The whole internet"), t("Needed by monitors and some integrations.")]] as const).map(([value, label, help]) => (
            <label key={value} className="choice"><input type="radio" name="egress" checked={network.egress === value} onChange={() => setNetwork({ ...network, egress: value })} />
              <span><b>{label}</b><span className="small muted">{help}</span></span></label>
          ))}
          {network.egress === "allowlist" && (
            <label className="lbl">{t("Allowed hosts, one per line")}
              <textarea className="field" rows={4} value={hostText} onChange={(e) => { setHostText(e.target.value); setNetwork({ ...network, egress_hosts: e.target.value.split(/\s+/).filter(Boolean) }); }} /></label>
          )}
          {network.egress === "internet" && (
            <label className="choice"><input type="checkbox" name="lan-access" checked={network.lan === true} onChange={(e) => setNetwork({ ...network, lan: e.target.checked })} />
              <span><b>{t("May reach devices in your local network")}</b><span className="small muted">{t("Only for applications that need it, such as monitoring or home automation. If it is taken over, it can reach your devices. This host stays closed either way.")}</span></span></label>
          )}
        </div>
      </Card>
      <Card title={t("Paths to other applications")} sub={t("Without a path, applications cannot see each other.")}>
        <div className="stack">
          {connections.map((c, i) => (
            <div key={i} className="row between small">
              <span><b>{c.to_workload}/{c.to_service}</b> : {c.port} — {c.reason || "–"}</span>
              <button className="btn small ghost" onClick={() => setConnections(connections.filter((_, j) => j !== i))}>{t("Remove")}</button>
            </div>
          ))}
          {targets.length === 0 ? <span className="muted small">{t("No other applications to connect to.")}</span> : <AddConnection targets={targets} onAdd={(c) => setConnections([...connections, c])} />}
        </div>
      </Card>
    </div>
  );
}

function AddConnection({ targets, onAdd }: { targets: Workload[]; onAdd: (c: Connection) => void }) {
  const t = useT();
  const [to, setTo] = useState(targets[0]?.id ?? "");
  const target = targets.find((w) => w.id === to);
  const ports = (target?.services ?? []).flatMap((s) => s.ports.map((p) => ({ service: s.name, port: p.container })));
  const [choice, setChoice] = useState(0);
  const [reason, setReason] = useState("");
  return (
    <div className="grid" style={{ gap: 8 }}>
      <div className="row">
        <select className="field" style={{ flex: 1 }} value={to} onChange={(e) => { setTo(e.target.value); setChoice(0); }} aria-label={t("Application")}>{targets.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}</select>
        <select className="field" style={{ flex: 1 }} value={choice} onChange={(e) => setChoice(Number(e.target.value))} aria-label={t("Port")}>{ports.map((p, i) => <option key={i} value={i}>{p.service}:{p.port}</option>)}</select>
      </div>
      <input className="field" placeholder={t("Why, e.g. sends measurements")} value={reason} onChange={(e) => setReason(e.target.value)} />
      <button className="btn small" disabled={!ports.length} onClick={() => ports[choice] && onAdd({ to_workload: to, to_service: ports[choice].service, port: ports[choice].port, reason })}><Icon name="plus" size={14} />{t("Add path")}</button>
    </div>
  );
}

// --- detail ------------------------------------------------------------------------------------------

