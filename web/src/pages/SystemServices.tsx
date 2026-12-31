import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { TaskSteps, useTask, type Task } from "./AddHost";
import { SystemApprovals } from "../components/SystemApprovals";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Choice, Field, Link, List, Section, State, type ActionResult, Waits } from "../elements";
import { TickBox } from "../elements/controls/native";
import { useCan, useData, useT } from "../lib";
import { Flow } from "../look/drawings";

type Provider = "builtin" | "managed" | "external" | "none" | "planned";
const providerOrder: Provider[] = ["builtin", "managed", "external", "none", "planned"];
type Slot = {
  slot: string; title: string; provider: Provider; detail: string; link: string;
  applications: { id: string; name: string; host_name: string | null; state: string; in_use: boolean; pages?: { id: string; title: string }[] }[];
};

type Directory = {
  mode: string;
  state: string;
  hostname: string | null;
  account: string | null;
  setup_available: boolean;
  web_url: string | null;
  checks: Record<string, number | null>;
};

function DirectoryDetails({ directory }: { directory: Directory }) {
  const t = useT();
  const labels: Record<string, string> = {
    user_find: t("Users"), group_find: t("Groups"), dnszone_find: t("DNS zones"),
    host_find: t("Hosts"), cert_find: t("Certificates"),
  };
  return <>
    {Object.entries(directory.checks).map(([key, count]) => (
      <span className="chip" key={key}>{labels[key]} · {count ?? t("Unknown")}</span>
    ))}
    {directory.web_url && <Link id="slots/directory/web" name={t("Open FreeIPA")} href={directory.web_url} small look="text" />}
  </>;
}

/** OpsTend's own account in the Directory, made once with an administrator's login. */
function DirectoryAccount({ directory, reload }: { directory: Directory; reload: () => void }) {
  const t = useT();
  const [taskId, setTaskId] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const task = useTask(taskId);
  const finished = task?.state === "done";
  useEffect(() => { if (finished) reload(); }, [finished, reload]);
  if (directory.state !== "connected") return null;
  async function make(): Promise<ActionResult> {
    setMessage("");
    try {
      const started = await api.post<Task>("/api/directory/account", { username: username.trim(), password });
      setPassword("");
      setTaskId(started.id);
      return { ok: true };
    } catch (error) {
      const reason = (error as Error).message;
      setMessage(reason);
      return { ok: false, reason };
    }
  }
  const off = task?.state === "running" ? t("Reading…") : !username.trim() || !password ? t("Fill in the fields marked * to go on.") : false;
  const accountForm = <form className="stack" onSubmit={(e) => { e.preventDefault(); if (!off) void make(); }}>
    <p className="small">{t("OpsTend signs in once as a Directory administrator to make its own account with the role OpsTend: names in DNS, hosts, people and groups. The administrator's password is used for this only and kept nowhere.")}</p>
    <Field id="directory/account/username" name={t("Administrator")} field="username" value={username} onChange={setUsername} maxLength={255} autoComplete="off" required />
    <Field id="directory/account/password" name={t("Password")} field="password" type="password" value={password} onChange={setPassword} maxLength={1024} autoComplete="off" required />
    <div><Button id="directory/account/make" name={t("Make OpsTend's account")} look="primary" effect="change" by="person" disabled={off} submit onPress={make} /></div>
    {message && <p role="status">{message}</p>}
    {task && <TaskSteps task={task} />}
  </form>;
  if (directory.account) {
    return <>
      <p className="small">{t("OpsTend works in the Directory with its own account {account}. It replaces the password every 30 days by itself.", { account: directory.account })}</p>
      <details><summary>{t("Make the account again")}</summary>{accountForm}</details>
    </>;
  }
  return <>
    <p className="small">{t("OpsTend has no account in the Directory yet, so it cannot read or change anything there.")}</p>
    {accountForm}
  </>;
}

type DirectoryVmState = {
  vm: { server: string; vmid: number; fqdn: string; address: string; node: string } | null;
  servers: { node: string; name: string; bridges: { name: string; address: string | null }[] }[];
  admin_password: boolean;
  backups: { id: string; created_at: string; node: string; bytes: number }[];
  outside: { data: string | null; full: string | null };
  whole: { id: string; created_at: string }[];
  last_whole: { at: string; image: boolean } | null;
};

/** The Directory in a VM OpsTend makes and runs on a Proxmox VE server of the fleet. */
function DirectoryVm({ directory, start }: { directory: Directory; start: (make: () => Promise<Job>) => Promise<ActionResult> }) {
  const t = useT();
  const { data, waiting } = useData<DirectoryVmState>("/api/directory/vm");
  const [server, setServer] = useState("");
  const [shown, setShown] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [bridge, setBridge] = useState("");
  const [restore, setRestore] = useState("");
  const [newer, setNewer] = useState(true);
  const [form, setForm] = useState({ fqdn: "ipa01.ipa.home.arpa", address: "", gateway: "", nameservers: "", memory_mb: "6144" });
  const set = (k: keyof typeof form, v: string) => setForm({ ...form, [k]: v });
  if (!data) return <Waits on={waiting} />;
  if (data.vm) {
    return <div className="stack">
      <p className="small">{t("OpsTend runs the Directory {name} in VM {vmid} on {server}.", { name: data.vm.fqdn, vmid: data.vm.vmid, server: data.vm.server })}</p>
      <p className="small muted" data-testid="directory-backups">{data.backups.length
        ? t("Backed up every night while it runs. Backups kept: {count}, the newest from {at}.", { count: data.backups.length, at: new Date(data.backups[0].created_at).toLocaleString() })
        : t("Backed up every night while it runs; no backup yet.")}</p>
      <p className="small muted" data-testid="directory-outside">{t("Outside the fleet: people, groups and DNS {data}; whole state {full}.", {
        data: data.outside.data ? new Date(data.outside.data).toLocaleString() : t("never"),
        full: data.outside.full ? new Date(data.outside.full).toLocaleString() : t("never"),
      })}</p>
      {data.last_whole?.image && <p className="small muted" data-testid="directory-image">{t("The last whole copy, of {at}, holds the image of FreeIPA it ran.", { at: new Date(data.last_whole.at).toLocaleString() })}</p>}
      {data.admin_password && <div className="row">
        <Button id="directory/vm/password" name={t("Show the administrator password")} effect="change" by="person" onPress={async () => {
          setMessage("");
          try {
            setShown((await api.post<{ password: string }>("/api/directory/admin-password", {})).password);
            return { ok: true };
          } catch (error) {
            const reason = (error as Error).message;
            setMessage(reason);
            return { ok: false, reason };
          }
        }} />
        {shown && <span className="small">admin · <code className="mono" data-testid="directory-admin-password">{shown}</code></span>}
      </div>}
      {message && <p role="status">{message}</p>}
    </div>;
  }
  if (directory.mode !== "disabled" && directory.state === "connected") {
    return <p className="small muted" data-testid="directory-not-backed-up">{t("OpsTend does not run this Directory and does not back it up.")}</p>;
  }
  const chosen = data.servers.find((s) => s.node === server) ?? data.servers[0];
  const via = chosen?.bridges.find((b) => b.name === bridge)?.name ?? chosen?.bridges[0]?.name ?? "";
  const memory = Number(form.memory_mb);
  const off = !form.fqdn.trim() || !form.address.trim() || !form.gateway.trim() || !via || !(memory >= 4096 && memory <= 65536)
    ? t("Fill in the fields marked * to go on.") : false;
  const copy = data.whole.find((c) => c.id === restore);
  const preview = () => start(() => api.post<Job>("/api/directory/vm", {
    ...(copy ? { restore: copy.id, newer_data: newer } : {}),
    server: chosen.node, bridge: via, address: form.address.trim(), gateway: form.gateway.trim(),
    nameservers: form.nameservers.split(/[\s,]+/).filter(Boolean), fqdn: form.fqdn.trim().toLowerCase(), memory_mb: memory,
  }));
  return <details>
    <summary>{t("Run the Directory in its own VM")}</summary>
    {!chosen ? <p className="small">{t("No Proxmox VE server of the fleet can take the Directory's VM yet.")}</p> :
    <form className="stack" onSubmit={(e) => { e.preventDefault(); if (!off) void preview(); }}>
      <p className="small">{t("OpsTend makes a Rocky Linux VM on the server, adds it as a node that runs nothing else, installs FreeIPA in it and makes its own account there. It keeps the administrator password sealed and shows it here on request.")}</p>
      {data.whole.length > 0 && <Choice id="directory/vm/restore" name={t("Start from")} field="restore" value={copy?.id ?? ""} onChange={setRestore} options={[{ value: "", name: t("A new, empty Directory") }, ...data.whole.map((c) => ({ value: c.id, name: t("The copy of the whole state of {at}", { at: new Date(c.created_at).toLocaleString() }) }))]} />}
      {copy && <TickBox checked={newer} onTick={setNewer}>{t("Then take in the newest data backup made after it")}</TickBox>}
      <Choice id="directory/vm/server" name={t("Proxmox VE server")} field="server" value={chosen.node} onChange={setServer} options={data.servers.map((s) => ({ value: s.node, name: s.name }))} />
      <Choice id="directory/vm/bridge" name={t("Bridge")} field="bridge" value={via} onChange={setBridge} options={chosen.bridges.map((b) => ({ value: b.name, name: `${b.name}${b.address ? ` · ${b.address}` : ""}` }))} />
      <Field id="directory/vm/fqdn" name={t("Host name")} field="fqdn" value={form.fqdn} onChange={(v) => set("fqdn", v)} maxLength={253} required />
      <Field id="directory/vm/address" name={t("Address with prefix")} field="address" mono placeholder="10.10.1.20/24" value={form.address} onChange={(v) => set("address", v)} maxLength={18} required />
      <Field id="directory/vm/gateway" name={t("Gateway")} field="gateway" mono value={form.gateway} onChange={(v) => set("gateway", v)} maxLength={15} required />
      <Field id="directory/vm/nameservers" name={t("Name servers (empty: those of the server)")} field="nameservers" mono value={form.nameservers} onChange={(v) => set("nameservers", v)} maxLength={60} />
      <Field id="directory/vm/memory" name={t("Memory (MB)")} field="memory_mb" type="number" min={4096} max={65536} step={512} value={form.memory_mb} onChange={(v) => set("memory_mb", v)} required />
      <div><Button id="directory/vm/preview" name={t("Preview")} look="primary" effect="change" disabled={off} submit onPress={preview} /></div>
    </form>}
  </details>;
}

function DirectoryConnection({ reload }: { reload: () => void }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const empty = { hostname: "", address: "", ca_pem: "", ca_sha256: "" };
  const [form, setForm] = useState(empty);
  const set = (k: keyof typeof form, v: string) => setForm({ ...form, [k]: v });
  async function connect(): Promise<ActionResult> {
    setBusy(true);
    setMessage("");
    try {
      const result = await api.put<{ state: string }>("/api/directory/external", {
        hostname: form.hostname.trim().toLowerCase(), address: form.address.trim(), ca_pem: form.ca_pem.trim(),
        ca_sha256: form.ca_sha256.replaceAll(":", "").trim().toLowerCase(),
      });
      setForm(empty);
      setMessage(result.state === "connected" ? t("External FreeIPA connected.") : t("Saved"));
      reload();
      return { ok: true };
    } catch (error) {
      const reason = (error as Error).message;
      setMessage(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }
  const off = !form.hostname.trim() || !form.address.trim() || !form.ca_pem.trim() || !form.ca_sha256.trim() ? t("Fill in the fields marked * to go on.") : false;
  return <details>
    <summary>{t("Connect external FreeIPA")}</summary>
    <form className="stack" onSubmit={(e) => { e.preventDefault(); if (!off && !busy) void connect(); }}>
      <p className="small">{t("Verify the CA fingerprint with the FreeIPA administrator. Switching servers does not move users, groups or enrolled hosts.")}</p>
      <Field id="directory/external/hostname" name={t("Host name")} field="hostname" value={form.hostname} onChange={(v) => set("hostname", v)} maxLength={253} required />
      <Field id="directory/external/address" name={t("Address")} field="address" value={form.address} onChange={(v) => set("address", v)} maxLength={15} required />
      <Field id="directory/external/ca" name={t("CA certificate")} field="ca_pem" lines={4} mono value={form.ca_pem} onChange={(v) => set("ca_pem", v)} maxLength={32768} required />
      <Field id="directory/external/fingerprint" name={t("CA fingerprint")} field="ca_sha256" mono value={form.ca_sha256} onChange={(v) => set("ca_sha256", v)} maxLength={95} required />
      <div><Button id="directory/external/connect" name={t("Verify and connect")} look="primary" effect="change" by="person" busy={busy} disabled={off} submit onPress={connect} /></div>
      {message && <p role="status">{message}</p>}
    </form>
  </details>;
}

/** Everything the system itself needs, and what provides it today. */
export function SystemServices() {
  const t = useT();
  const { data, reload } = useData<Slot[]>("/api/system-services");
  const canConnect = useCan("admin");
  const setup = useJobFlow();
  const { data: directory, reload: reloadDirectory, waiting: unread } = useData<Directory>("/api/directory");
  if (!data) return <Loading />;
  const words: Record<Provider, string> = {
    builtin: t("Built in"), managed: t("Run by OpsTend"), external: t("External"),
    none: t("Not set up"), planned: t("Not possible yet"),
  };
  // What a person must know about an application next to its name.
  const down: Record<string, string> = { stopped: t("Stopped"), failed: t("Failed"), expired: t("Expired") };
  const groups = providerOrder.map((provider) => ({ provider, slots: data.filter((s) => s.provider === provider) })).filter((g) => g.slots.length);
  return (
    <>
    <SystemApprovals />
    {/* The Directory adds to its place in the list, and a whole part below. */}
    <Waits on={unread} />
    <Section id="slots" name={t("System services")} sub={t("What the system itself needs. Each place is filled by something built in, an application OpsTend runs, or somebody else's service.")} flush>
      <div className="slot-drawing"><Flow label={t("OpsTend uses {places} places for what it needs.", { places: data.length })}
        stages={[{ things: [{ key: "opstend", name: "OpsTend" }] }, { things: groups.map((g) => ({ key: g.provider, name: words[g.provider], note: g.slots.map((s) => s.title).join(", ") })) }]} /></div>
      {groups.map(({ provider, slots }) => (
        <section key={provider} aria-label={words[provider]}>
          <h3 className="slot-group-heading small muted">{words[provider]}</h3>
          <List id={`slots/${provider}`} name={words[provider]} items={slots} idOf={(s) => s.slot} nameOf={(s) => s.title}>
            {(s) => (
              <div className={`slot ${s.provider}`} data-testid={`slot-${s.slot}`}>
                <div className="row between">
                  <b>{s.title}</b>
                  <State tone={s.provider === "planned" || s.provider === "none" ? "plain" : "ok"}>{words[s.provider]}</State>
                </div>
                <span className="small muted">{s.detail}</span>
                <span className="row small">
                  {s.applications.map((a) => (
                    <Link key={a.id} id={`slots/${s.slot}/app-${a.id}`} name={[a.name, a.host_name, down[a.state], a.in_use ? null : t("not in use")].filter(Boolean).join(" · ")} to={`/apps/${a.id}`} small look="quiet" />
                  ))}
                  {/* The pages these applications bring (panel), right under their slot. */}
                  {s.applications.flatMap((a) => (a.pages ?? []).map((p) => (
                    <Link key={`${a.id}/${p.id}`} id={`slots/${s.slot}/page-${a.id}-${p.id}`} name={`${a.name} · ${p.title}`} to={`/apps/${a.id}?tab=${p.id}`} small look="quiet" data-testid={`slot-page-${a.id}-${p.id}`} />
                  )))}
                  {s.slot === "directory" && directory && <DirectoryDetails directory={directory} />}
                  {s.link && <Link id={`slots/${s.slot}/open`} name={s.provider === "none" ? t("Set up") : t("Open")} to={s.link} small look="quiet" />}
                </span>
              </div>
            )}
          </List>
        </section>
      ))}
    </Section>
    {canConnect && directory && <Section id="directory" name={t("Linux directory, DNS and certificates")}>
      <div className="stack">
        {directory.setup_available && (directory.mode !== "directory" || directory.state !== "connected") &&
          <div><Button id="directory/setup" name={t("Set up Grethel Labs Directory")} look="primary" effect="change" onPress={() => setup.start(() => api.post<Job>("/api/directory/setup", {}))} /></div>}
        {setup.dialog}
        <DirectoryVm directory={directory} start={(make) => setup.start(make)} />
        <DirectoryAccount directory={directory} reload={() => { reloadDirectory(); reload(); }} />
        <DirectoryConnection reload={() => { reloadDirectory(); reload(); }} />
      </div>
    </Section>}
    </>
  );
}
