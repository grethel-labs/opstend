// Installing one adapter: settings, where and how, check. The way is stations on top, a drawing
// shows where the application will sit and what flows, and the way on is a bar at the bottom.
import { useEffect, useMemo, useState } from "react";
import { api, ApiError, type Job } from "../api";
import { RunCatalogTrial } from "../components/RunCatalogTrial";
import { ReadAgain } from "../components/ReadAgain";
import { ContainerSetup } from "./ContainerSetup";
import { SourceBuildCard } from "../components/SourceBuild";
import { defaultBindings, fromSubscription, InstallBindings, subscribedServices } from "../config/InstallBindings";
import { InstallBindingsSummary } from "../config/InstallBindingsSummary";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Choice, Field, Link, Section, Setting, Switch, Text, type ActionResult } from "../elements";
import { useCan, useData, useRoute, useSession, useT } from "../lib";
import { Flow, HostBox } from "../look/drawings";
import type { Subscriptions } from "../subscriptions/model";
import type { Kept } from "./KeptData";
import { NetworkEditor } from "./NetworkEditor";
import { paths } from "./paths";
import { shopPath } from "./routes";
import { Way } from "./Way";
import { devicesOf, type Adapter, type Connection, type DeviceReq, type Network, type Preview, type Workload } from "./workload";
import "./shop.css";

const RUNTIME_NAMES: Record<string, string> = { podman: "Container on the host (Podman)", "proxmox-lxc": "Proxmox container", "proxmox-vm": "Virtual machine on Proxmox", "libvirt-vm": "Virtual machine on the host (libvirt)" };
const RUNTIME_HELP: Record<string, string> = { podman: "Runs next to the other applications on the host.", "proxmox-lxc": "Its own Proxmox container for each part, with its own network address." };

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
  // Data kept of a removed application: installing under its name takes it up again (`?kept=`).
  const { data: keptData } = useData<Kept[]>("/api/kept-data", ["workload"]);
  // A virtual machine no record points at, which a person asked to take up with its data.
  const [machine, setMachine] = useState("");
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
  // A fixed address of its own machine. What runs it, and which ways have such an address, are
  // kept from the last answer that said so: the fields stay while a half-typed address is refused.
  const [address, setAddress] = useState("");
  const [gateway, setGateway] = useState("");
  const [answered, setAnswered] = useState("");
  const [ownGateway, setOwnGateway] = useState<string[] | null>(null); // null: not said, by an older node
  const ownAddress = !!ownGateway?.includes(runtime ?? answered);
  const [read, setRead] = useState(0);
  const [error, setError] = useState<string | null>(null);
  // After the start the list is back: the tile shows the way of the job (#473).
  const flow = useJobFlow(() => shopPath());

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

  const wanted = params.get("kept");
  const old = (keptData ?? []).find((k) => k.id === id && !k.only_backups);
  const onlyBackups = (keptData ?? []).find((k) => k.id === id && k.only_backups);
  useEffect(() => {
    const back = (keptData ?? []).find((k) => k.id === wanted);
    if (adapter && back) { setId(back.id); setName(back.name); }
  }, [adapter, keptData, wanted]);

  const request = useMemo(() => {
    // With kept data the application is installed as it was: nothing else is asked or sent.
    if (old) return { adapter: adapterId, id, name, environment: "production" as const, ...(address ? { address } : {}) };
    // What comes from a subscription is not sent typed: the server refuses both at once.
    const taken = new Set((adapter?.settings ?? []).filter((s) => fromSubscription(s, bound)).map((s) => s.name));
    const keep = <V,>(values: Record<string, V>) => Object.fromEntries(Object.entries(values).filter(([k]) => !taken.has(k)));
    return {
      adapter: adapterId, id, name, settings: keep(settings), secrets: keep(secrets), resources, devices, network, connections, environment, host, assessment, pending: wantsPending, runtime,
      ...(services.size && subs ? { subscriptions: bound } : {}),
      ...(machine ? { machine } : {}),
      ...(ownAddress && address.trim() ? { address: address.trim(), gateway: gateway.trim() } : {}),
    };
  }, [adapterId, adapter, id, name, settings, secrets, resources, devices, network, connections, environment, host, assessment, wantsPending, runtime, services, subs, bound, old, ownAddress, address, gateway, machine]);

  useEffect(() => {
    if (step < ids.indexOf("where")) return;
    // Debounced, and an answer that was overtaken is dropped: the last selection wins.
    let current = true;
    const timer = window.setTimeout(() => {
      api.post<Preview>("/api/workloads/preview", { ...request, secrets: {} }).then(
        (p) => { if (current) { setPreview(p); setError(null); setAnswered(p.runtime ?? ""); if (p.own_gateway) setOwnGateway(p.own_gateway); } },
        (e) => { if (current) { setPreview(null); setError(String(e.message)); } });
    }, 250);
    return () => { current = false; window.clearTimeout(timer); };
  }, [request, step, read]);

  if (entry && wantsPending && !entry.pending) return <Text id="install/none" name={t("No new version of this adapter waits for approval.")}><p className="muted">{t("No new version of this adapter waits for approval.")}</p></Text>;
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
  const taken = t("A sandbox {name} exists already. Remove or discard it under Sandboxes, or go back and choose another short name.", { name: `${id}-sbx` });
  const missing = t("Fill in the fields marked * to go on.");
  // Why the way on is not open yet, said on the button.
  const stuck = cur === "settings"
    ? (old ? false : missingSecret || missingValue || !name ? missing : !idOk ? t("That short name is taken or has other characters.") : waitsForBindings ? t("Reading…") : false)
    : cur === "where" ? (!old && environment === "sandbox" && sandboxTaken ? t("A sandbox with this short name exists already.") : false)
    : !preview?.host && t("No host can take it yet.");
  const start = (): Promise<ActionResult> => flow.start(() => api.post<Job>("/api/workloads", request).catch((e: unknown) => {
    // A binding refused (403), a typed value for a bound setting (422), a source not readable (503).
    if (e instanceof ApiError && [403, 422, 503].includes(e.status)) throw new Error(`${e.message} ${t("Nothing was installed.")}`);
    throw e;
  }));
  const put = (setting: string, value: unknown) => setSettings({ ...settings, [setting]: value });

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="install/applications" name={t("Applications")} to={shopPath()} /></div>
          <h1>{t("Install {name}", { name: adapter.name })}</h1>
          <p className="muted">{adapter.description}</p>
        </div>
        {canAct && !session.demo && ready && !adapter.build && <RunCatalogTrial adapterId={adapterId} canTrial={!!adapter.tests?.length} />}
      </div>
      <Way names={steps} step={step + lead} />
      {wantsPending && entry && <div className="banner">{t("Version {version} waits for approval and runs only in a sandbox. Applications keep version {approved} until it is approved and they are updated.", { version: adapter.version, approved: entry.version })}</div>}
      {adapter.notes.map((n) => <div key={n} className="banner">{n}</div>)}
      {assessment && <div className="banner"><Link id="install/assessment" name={t("Install the exact images from assessment {id}.", { id: assessment })} to={`/jobs/${encodeURIComponent(assessment)}`} /></div>}

      {onlyBackups && <div className="banner" data-testid="install-backups">
          <p>{t("Backups of {name} are kept. Install it, then open it and restore one of them.", { name: onlyBackups.name })}</p>
        </div>}
      {old && (
        <div className="banner" data-testid="install-kept">
          <p>{t("{name} has data kept on {host}. It is installed as it was: the same version, settings and passwords. Change them afterwards.", { name: old.name, host: old.host_name })}</p>
          {cur === "settings" && <Button id="install/kept/other" name={t("Start without that data under another name")} small effect="draft"
            onPress={async () => { setId(`${old.id}-2`.slice(0, 31)); setName(`${old.name} 2`); return { ok: true }; }} />}
        </div>
      )}

      {cur === "settings" && (
        <Section id="install/settings" name={t("Settings")}>
          <div className="app-fields">
            <Field id="install/name" name={t("Name")} field="app-name" value={name} onChange={setName} />
            <Field id="install/id" name={t("Short name")} help={t("Lowercase letters, digits and dashes; used for containers and networks.")} field="app-id" value={id}
              problem={idOk ? undefined : t("That short name is taken or has other characters.")} onChange={(v) => setId(v.toLowerCase().replace(/[^a-z0-9-]/g, "-"))} />
          </div>
          {!old && <div className="app-settings">
            {typed.filter((s) => !s.template).map((s) => {
              const common = { id: `install/settings/${s.name}`, name: s.required && !s.generate ? `${s.label} *` : s.label, help: s.help || undefined, field: `setting-${s.name}` };
              if (s.type === "secret") {
                return <Setting key={s.name} {...common} type="secret" typed={secrets[s.name] ?? ""} onTyped={(v) => setSecrets({ ...secrets, [s.name]: v })}
                  origin={s.generate ? t("Leave empty and OpsTend makes up a strong one. Kept in OpenBao.") : t("Kept in OpenBao; never shown again or written to jobs.")} />;
              }
              if (s.type === "boolean") return <Setting key={s.name} {...common} type="yes-no" value={Boolean(settings[s.name])} onChange={(v) => put(s.name, v)} />;
              const value = String(settings[s.name] ?? "");
              if (s.type === "select") return <Setting key={s.name} {...common} type="choice" value={value} options={s.options.map((o) => ({ value: o, name: o }))} onChange={(v) => put(s.name, v)} />;
              return <Setting key={s.name} {...common} type={s.type === "number" ? "number" : "text"} value={value} onChange={(v: string) => put(s.name, v)} />;
            })}
          </div>}
          {!old && services.size > 0 && bindings && subs && <InstallBindings services={services} subs={subs} bindings={bindings} onBind={(service, holder) => setBindings({ ...bindings, [service]: holder })} />}
          {!old && services.size > 0 && subsError && <div className="banner warn small" data-testid="install-bindings-error">{t("The subscriptions cannot be read now ({error}); type the values in.", { error: subsError })}</div>}
          {!old && (missingSecret || missingValue) && <p className="small muted" data-testid="required-hint">{missing}</p>}
        </Section>
      )}

      {cur === "settings" && !old && (
        <details className="app-advanced" data-testid="advanced">
          <summary><b>{t("Advanced")}</b> <span className="muted small">{t("Resources, devices and network are filled in from the adapter.")}</span></summary>
          <Section id="install/resources" name={t("Resources and devices")} sub={t("Limits protect the other applications on the same host.")}>
            <div className="app-fields">
              <Field id="install/resources/cpus" name="CPU" field="cpus" type="number" min={0.1} step={0.25} value={String(resources.cpus)} onChange={(v) => setResources({ ...resources, cpus: Number(v) })} />
              <Field id="install/resources/memory" name={t("Memory (MB)")} field="memory_mb" type="number" min={32} step={64} value={String(resources.memory_mb)} onChange={(v) => setResources({ ...resources, memory_mb: Number(v) })} />
              <Field id="install/resources/storage" name={t("Storage (GB)")} field="storage_gb" type="number" min={1} value={String(resources.storage_gb)} onChange={(v) => setResources({ ...resources, storage_gb: Number(v) })} />
            </div>
            <h3>{t("Devices")}</h3>
            <p className="muted small">{t("A device gives the application direct hardware access. Only add what it needs.")}</p>
            <div className="app-fields">
              {(["gpu", "usb", "display", "serial", "audio"] as const).map((kind) => {
                const offered = devicesOf(adapter).find((d) => d.kind === kind);
                const on = devices.some((d) => d.kind === kind);
                const title = { gpu: t("Graphics card"), usb: t("USB device"), display: t("Display output (HDMI/DP)"), serial: t("Serial port"), audio: t("Audio") }[kind];
                return (
                  <div key={kind} className="app-device">
                    <Switch id={`install/devices/${kind}`} name={title} field={`device-${kind}`} on={on}
                      onChange={(yes) => setDevices(yes ? [...devices, { kind, selector: offered?.selector ?? "", optional: false, reason: offered?.reason ?? "" }] : devices.filter((d) => d.kind !== kind))}>
                      <span><b>{title}</b><span className="small muted">{offered?.reason || { gpu: t("Video transcoding, AI models"), usb: t("Zigbee stick, scanner, dongle"), display: t("Show a dashboard on a screen"), serial: t("Meters and controllers"), audio: t("Speakers and microphones") }[kind]}</span></span>
                    </Switch>
                    {on && kind === "usb" && <Field id="install/devices/usb/selector" name={t("vendor:product, e.g. 10c4:ea60")} value={devices.find((d) => d.kind === "usb")?.selector ?? ""} onChange={(v) => setDevices(devices.map((d) => d.kind === "usb" ? { ...d, selector: v } : d))} />}
                  </div>
                );
              })}
            </div>
          </Section>
          <NetworkEditor id="install/network" network={network} setNetwork={setNetwork} connections={connections} setConnections={setConnections} self={id} />
          {adapter.build && <SourceBuildCard adapterId={adapter.id} build={adapter.build} built={adapter.built ?? []} onSaved={reloadAdapter} />}
        </details>
      )}

      {cur === "where" && old && (
        <Section id="install/where-kept" name={t("Where")}>
          <p>{t("It runs where its data is: on {host}.", { host: old.host_name })}</p>
          <Field id="install/address" name={t("Fixed address in your network (optional)")} help={t("Only needed when its ports are taken in the meantime.")} field="address" value={address} onChange={setAddress} />
          {!preview ? (error ? <div className="banner warn small" role="alert" data-testid="preview-refused">{error}</div> : <Loading />)
            : preview.problems.map((p) => <div key={p} className="banner warn small" role="alert">{p}</div>)}
        </Section>
      )}
      {cur === "where" && !old && preview?.lost?.can_take && !machine && (
        <div className="banner" data-testid="install-lost">
          <p>{t("A virtual machine named {machine} is already there, with data in it.", { machine: preview.lost.machine })}</p>
          <Button id="install/lost/take" name={t("Take up this machine with its data")} small effect="draft"
            onPress={async () => { setMachine(preview.lost!.machine); setEnvironment("production"); return { ok: true }; }} />
        </div>
      )}
      {cur === "where" && !old && <Where preview={preview} error={error} host={host} setHost={setHost} assessedHost={assessedHost} onRead={() => setRead((n) => n + 1)}
        name={name} environment={environment} setEnvironment={setEnvironment} ready={ready} taken={sandboxTaken ? taken : null} runtime={runtime} setRuntime={setRuntime} existing={existing ?? []}
        fixed={ownAddress ? { address, setAddress, gateway, setGateway } : null} unsaid={!!preview && !ownGateway && !!(runtime ?? answered)} />}

      {cur === "check" && (preview
        ? <Check preview={preview} name={name} services={services} subs={subs ?? null} bound={bound} />
        : error ? <div className="banner warn small" role="alert" data-testid="preview-refused">{error}</div> : <Loading />)}

      <div className="app-step-bar">
        <Button id="install/back" name={t("Back")} effect="look" disabled={step === 0 && !shop?.hasVariant && t("This is the first step.")}
          onPress={async () => { if (step === 0) shop?.onVariant(); else setStep((s) => Math.max(0, s - 1)); return { ok: true }; }} />
        <span className="small muted">{stuck}</span>
        {step < ids.length - 1
          ? <Button id="install/next" name={t("Next")} look="primary" effect="look" disabled={stuck} onPress={async () => { setStep((s) => Math.min(ids.length - 1, s + 1)); return { ok: true }; }} />
          : <Button id="install/start" name={environment === "sandbox" && !old ? t("Start the sandbox") : t("Install")} look="primary" effect="change" disabled={stuck} onPress={start} />}
      </div>
      {flow.dialog}
    </>
  );
}

/** Where and how: the choice, and the chosen host drawn with what runs on it. */
function Where({ preview, error, host, setHost, assessedHost, onRead, name, environment, setEnvironment, ready, taken, runtime, setRuntime, existing, fixed, unsaid }: {
  preview: Preview | null; error: string | null; host: string | null; setHost: (h: string) => void; assessedHost: string | null; onRead: () => void;
  name: string; environment: "sandbox" | "production"; setEnvironment: (e: "sandbox" | "production") => void; ready: boolean; taken: string | null;
  runtime: string | null; setRuntime: (r: string) => void; existing: Workload[];
  fixed: { address: string; setAddress: (v: string) => void; gateway: string; setGateway: (v: string) => void } | null;
  unsaid: boolean; // an older node answered: whether it takes a fixed address is not known
}) {
  const t = useT();
  const chosen = preview?.candidates.find((c) => c.host_id === (host ?? preview.host));
  const added = { key: "new", name, note: environment === "sandbox" ? t("new, in a sandbox") : t("new") };
  const inside = [added, ...existing.filter((w) => w.host_id === chosen?.host_id && w.environment === "production").map((w) => ({ key: w.id, name: w.name }))];
  return (
    <>
      {chosen && <HostBox label={`${chosen.name}: ${inside.map((x) => ("note" in x ? `${x.name} (${x.note})` : x.name)).join(", ")}`} host={{ key: chosen.host_id, name: chosen.name }} inside={inside} />}
      <div className="grid cols-2">
        <Section id="install/how" name={t("How")}>
          <div className="stack">
            <Choice id="install/environment" name={t("How")} labelHidden look="list" field="env" value={environment} onChange={(v) => setEnvironment(v as "sandbox" | "production")}
              options={[
                { value: "sandbox", name: t("Test in a sandbox first (recommended)"), help: t("No internet, no real data, removed automatically after a few hours. Take it into operation when the checks pass.") },
                { value: "production", name: t("Install for operation"), disabled: !ready, help: ready ? t("Uses the network rules from the previous step.") : t("Available after the adapter passed a sandbox and an administrator approved it.") },
              ]} />
            {environment === "sandbox" && taken && <div className="banner warn small">{taken}</div>}
            {preview?.runtimes && Object.keys(preview.runtimes).length > 1 && (
              <Choice id="install/runtime" name={t("Runs as")} look="list" field="runtime" value={runtime ?? (preview.runtime || "podman")} onChange={setRuntime}
                options={Object.entries(preview.runtimes).map(([key, why]) => ({ value: key, name: RUNTIME_NAMES[key] ? t(RUNTIME_NAMES[key]) : key, disabled: !!why, help: why || (RUNTIME_HELP[key] ? t(RUNTIME_HELP[key]) : undefined) }))} />
            )}
            {preview?.containers && preview.host && (!preview.containers.runtime || preview.runtimes?.[preview.containers.runtime]) && (
              <ContainerSetup key={preview.host} host={preview.host} missing={preview.containers} onRead={onRead} />
            )}
            {unsaid && <p className="small muted" data-testid="address-unsaid">{t("A fixed address for a virtual machine cannot be chosen right now: a node with an older version of OpsTend answered. Reload this page once all nodes are updated.")}</p>}
            {fixed && <>
              <Field id="install/address" name={t("Fixed address of the virtual machine")} help={t("Empty: your network hands one out (DHCP). Else with its prefix, such as 192.168.1.50/24.")}
                field="vm-address" mono value={fixed.address} onChange={fixed.setAddress} maxLength={18} />
              {fixed.address.trim() && <Field id="install/gateway" name={t("Gateway of this address")} help={t("Empty: the same as the server's.")}
                field="vm-gateway" mono value={fixed.gateway} onChange={fixed.setGateway} maxLength={15} />}
            </>}
          </div>
        </Section>
        <Section id="install/hosts" name={t("Where")} sub={t("Hosts are ranked by what is not yet promised to applications, and by the requested devices. A host can be idle and still have little left: what applications were promised is held for them.")}>
          {!preview ? (error ? <div className="banner warn small" role="alert" data-testid="preview-refused">{error}</div> : <Loading />) : (
            <>
              <Choice id="install/host" name={t("Where")} labelHidden look="list" field="host" value={host ?? preview.host ?? ""} onChange={setHost}
                options={preview.candidates.map((c) => ({
                  value: c.host_id, name: c.name, disabled: !c.fits || (assessedHost !== null && c.host_id !== assessedHost),
                  help: <>
                    <span>{t("{cpu} CPU · {memory} GB not yet promised to applications", { cpu: c.free_cpu, memory: Math.round(c.free_memory_mb / 1024 * 10) / 10 })}</span>
                    {c.devices.length > 0 && <span> · {c.devices.join(", ")}</span>}
                    {!c.fits && <span> · {c.reasons.join("; ")}</span>}
                  </>,
                }))} />
              <ReadAgain candidates={preview.candidates} onRead={onRead} />
            </>
          )}
        </Section>
      </div>
    </>
  );
}

/** The last look: what will sit where, what flows, and what OpsTend will do. */
function Check({ preview, name, services, subs, bound }: {
  preview: Preview; name: string; services: ReturnType<typeof subscribedServices>; subs: Subscriptions | null; bound: Record<string, string>;
}) {
  const t = useT();
  const w = preview.workload;
  const flows = paths(t, w);
  const host = preview.candidates.find((c) => c.host_id === w.host_id) ?? preview.candidates.find((c) => c.host_id === preview.host);
  return (
    <>
      {host && <HostBox label={`${host.name}: ${name} (${w.services.map((s) => s.name).join(", ")})`} host={{ key: host.host_id, name: host.name }}
        inside={w.services.map((s) => ({ key: s.name, name: s.name, note: name }))} />}
      <Section id="install/flows" name={t("Isolation and paths")}>
        <Flow label={flows.label} stages={flows.stages} />
        <Text id="install/flows/lines" name={t("Isolation and paths")}
          value={[...preview.isolation.map((l) => `${l.ok ? "✓" : "!"} ${l.text}`), ...preview.problems.map((p) => `! ${p}`)].join("\n")}>
          <ul className="checklist">
          {preview.isolation.map((l, i) => <li key={i}><span className={l.ok ? "yes" : "attn"}>{l.ok ? "✓" : "!"}</span><span>{l.text}</span></li>)}
        </ul>
        </Text>
        {preview.problems.map((p) => <div key={p} className="banner warn">{p}</div>)}
      </Section>
      <Section id="install/steps" name={t("What OpsTend will do")}>
        <Text id="install/steps/list" name={t("What OpsTend will do")} value={preview.steps.map((s, i) => `${i + 1}. ${s}`).join("\n")}>
          <ol className="steps">{preview.steps.map((s, i) => <li key={i}><span className="dot">{i + 1}</span><div>{s}</div></li>)}</ol>
        </Text>
      </Section>
      {services.size > 0 && <InstallBindingsSummary services={services} subs={subs} bindings={bound} />}
    </>
  );
}
