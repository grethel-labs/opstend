import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { TaskSteps, useTask, type Task } from "./AddHost";
import { SystemApprovals } from "../components/SystemApprovals";
import { Card, Loading, Pill, useJobFlow } from "../components/ui";
import { href, useCan, useData, useT } from "../lib";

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
    {directory.web_url && <a href={directory.web_url} target="_blank" rel="noreferrer">{t("Open FreeIPA")}</a>}
  </>;
}

/** OpsTend's own account in the Directory, made once with an administrator's login. */
function DirectoryAccount({ directory, reload }: { directory: Directory; reload: () => void }) {
  const t = useT();
  const [taskId, setTaskId] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const task = useTask(taskId);
  const finished = task?.state === "done";
  useEffect(() => { if (finished) reload(); }, [finished, reload]);
  if (directory.state !== "connected") return null;
  const accountForm = <form className="stack" onSubmit={async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    setMessage("");
    try {
      const started = await api.post<Task>("/api/directory/account", {
        username: String(fields.get("username")).trim(),
        password: String(fields.get("password")),
      });
      form.reset();
      setTaskId(started.id);
    } catch (error) {
      setMessage((error as Error).message);
    }
  }}>
    <p className="small">{t("OpsTend signs in once as a Directory administrator to make its own account with the role OpsTend: names in DNS, hosts, people and groups. The administrator's password is used for this only and kept nowhere.")}</p>
    <label className="lbl">{t("Administrator")}<input className="field" name="username" defaultValue="admin" required maxLength={255} autoComplete="off" /></label>
    <label className="lbl">{t("Password")}<input className="field" name="password" type="password" required maxLength={1024} autoComplete="off" /></label>
    <button className="btn primary" disabled={task?.state === "running"}>{t("Make OpsTend's account")}</button>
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
};

/** The Directory in a VM OpsTend makes and runs on a Proxmox VE server of the fleet. */
function DirectoryVm({ directory, start }: { directory: Directory; start: (make: () => Promise<Job>) => void }) {
  const t = useT();
  const { data } = useData<DirectoryVmState>("/api/directory/vm");
  const [server, setServer] = useState("");
  const [shown, setShown] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  if (!data) return null;
  if (data.vm) {
    return <div className="stack">
      <p className="small">{t("OpsTend runs the Directory {name} in VM {vmid} on {server}.", { name: data.vm.fqdn, vmid: data.vm.vmid, server: data.vm.server })}</p>
      <p className="small muted" data-testid="directory-backups">{data.backups.length
        ? t("Backed up every night while it runs. Backups kept: {count}, the newest from {at}.", { count: data.backups.length, at: new Date(data.backups[0].created_at).toLocaleString() })
        : t("Backed up every night while it runs; no backup yet.")}</p>
      {data.admin_password && <div className="row">
        <button className="btn" type="button" onClick={async () => {
          setMessage("");
          try {
            setShown((await api.post<{ password: string }>("/api/directory/admin-password", {})).password);
          } catch (error) {
            setMessage((error as Error).message);
          }
        }}>{t("Show the administrator password")}</button>
        {shown && <span className="small">admin · <code className="mono" data-testid="directory-admin-password">{shown}</code></span>}
      </div>}
      {message && <p role="status">{message}</p>}
    </div>;
  }
  if (directory.mode !== "disabled" && directory.state === "connected") return null;
  const chosen = data.servers.find((s) => s.node === server) ?? data.servers[0];
  return <details>
    <summary>{t("Run the Directory in its own VM")}</summary>
    {!chosen ? <p className="small">{t("No Proxmox VE server of the fleet can take the Directory's VM yet.")}</p> :
    <form className="stack" onSubmit={(event) => {
      event.preventDefault();
      const fields = new FormData(event.currentTarget);
      const text = (name: string) => String(fields.get(name) ?? "").trim();
      const nameservers = text("nameservers").split(/[\s,]+/).filter(Boolean);
      start(() => api.post<Job>("/api/directory/vm", {
        server: chosen.node, bridge: text("bridge"), address: text("address"), gateway: text("gateway"),
        nameservers, fqdn: text("fqdn").toLowerCase(), memory_mb: Number(text("memory_mb")),
      }));
    }}>
      <p className="small">{t("OpsTend makes a Rocky Linux VM on the server, adds it as a node that runs nothing else, installs FreeIPA in it and makes its own account there. It keeps the administrator password sealed and shows it here on request.")}</p>
      <label className="lbl">{t("Proxmox VE server")}<select className="field" value={chosen.node} onChange={(e) => setServer(e.target.value)}>
        {data.servers.map((s) => <option key={s.node} value={s.node}>{s.name}</option>)}
      </select></label>
      <label className="lbl">{t("Bridge")}<select className="field" name="bridge" required>
        {chosen.bridges.map((b) => <option key={b.name} value={b.name}>{b.name}{b.address ? ` · ${b.address}` : ""}</option>)}
      </select></label>
      <label className="lbl">{t("Host name")}<input className="field" name="fqdn" defaultValue="ipa01.ipa.home.arpa" required maxLength={253} /></label>
      <label className="lbl">{t("Address with prefix")}<input className="field mono" name="address" placeholder="10.10.1.20/24" required maxLength={18} /></label>
      <label className="lbl">{t("Gateway")}<input className="field mono" name="gateway" required maxLength={15} /></label>
      <label className="lbl">{t("Name servers (empty: those of the server)")}<input className="field mono" name="nameservers" maxLength={60} /></label>
      <label className="lbl">{t("Memory (MB)")}<input className="field" name="memory_mb" type="number" min={4096} max={65536} step={512} defaultValue={6144} required /></label>
      <button className="btn primary">{t("Preview")}</button>
    </form>}
  </details>;
}

function DirectoryConnection({ reload }: { reload: () => void }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  return <details>
    <summary>{t("Connect external FreeIPA")}</summary>
    <form className="stack" onSubmit={async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const fields = new FormData(form);
      setBusy(true);
      setMessage("");
      try {
        const result = await api.put<{ state: string }>("/api/directory/external", {
          hostname: String(fields.get("hostname")).trim().toLowerCase(),
          address: String(fields.get("address")).trim(),
          ca_pem: String(fields.get("ca_pem")).trim(),
          ca_sha256: String(fields.get("ca_sha256")).replaceAll(":", "").trim().toLowerCase(),
        });
        form.reset();
        setMessage(result.state === "connected" ? t("External FreeIPA connected.") : t("Saved"));
        reload();
      } catch (error) {
        setMessage((error as Error).message);
      } finally {
        setBusy(false);
      }
    }}>
      <p className="small">{t("Verify the CA fingerprint with the FreeIPA administrator. Switching servers does not move users, groups or enrolled hosts.")}</p>
      <label className="lbl">{t("Host name")}<input className="field" name="hostname" required maxLength={253} /></label>
      <label className="lbl">{t("Address")}<input className="field" name="address" required maxLength={15} /></label>
      <label className="lbl">{t("CA certificate")}<textarea className="field mono" name="ca_pem" required maxLength={32768} /></label>
      <label className="lbl">{t("CA fingerprint")}<input className="field mono" name="ca_sha256" required maxLength={95} /></label>
      <button className="btn primary" disabled={busy}>{t("Verify and connect")}</button>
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
  const { data: directory, reload: reloadDirectory } = useData<Directory>("/api/directory");
  if (!data) return <Loading />;
  const words: Record<Provider, string> = {
    builtin: t("Built in"), managed: t("Run by OpsTend"), external: t("External"),
    none: t("Not set up"), planned: t("Not possible yet"),
  };
  // What a person must know about an application next to its name.
  const down: Record<string, string> = { stopped: t("Stopped"), failed: t("Failed"), expired: t("Expired") };
  return (
    <>
    <SystemApprovals />
    <Card title={t("System services")} sub={t("What the system itself needs. Each place is filled by something built in, an application OpsTend runs, or somebody else's service.")} flush>
      {providerOrder.map((provider) => {
        const slots = data.filter((s) => s.provider === provider);
        if (!slots.length) return null;
        return <section key={provider} aria-label={words[provider]}>
          <h3 className="slot-group-heading small muted">{words[provider]}</h3>
          <ul className="slots">
            {slots.map((s) => (
              <li key={s.slot} className={`slot ${s.provider}`} data-zorec={`slot-${s.slot}`}>
                <div className="row between">
                  <b>{s.title}</b>
                  <Pill state={s.provider === "planned" || s.provider === "none" ? "unknown" : "system"}>{words[s.provider]}</Pill>
                </div>
                <span className="small muted">{s.detail}</span>
                <span className="row small">
                  {s.applications.map((a) => (
                    <a key={a.id} className={`chip ${a.in_use ? "role-system" : "unused"}`} href={href(`/apps/${a.id}`)} data-zorec={`slot-app-${a.id}`}>
                      {a.name}{a.host_name ? ` · ${a.host_name}` : ""}{down[a.state] ? ` · ${down[a.state]}` : ""}{a.in_use ? "" : ` · ${t("not in use")}`}
                    </a>
                  ))}
                  {/* The pages these applications bring (panel), right under their slot. */}
                  {s.applications.flatMap((a) => (a.pages ?? []).map((p) => (
                    <a key={`${a.id}/${p.id}`} href={href(`/apps/${a.id}?tab=${p.id}`)} data-testid={`slot-page-${a.id}-${p.id}`}>{a.name} · {p.title}</a>
                  )))}
                  {s.slot === "directory" && directory && <DirectoryDetails directory={directory} />}
                  {s.link && <a href={href(s.link)}>{s.provider === "none" ? t("Set up") : t("Open")}</a>}
                </span>
              </li>
            ))}
          </ul>
        </section>;
      })}
    </Card>
    {canConnect && directory && <Card title={t("Linux directory, DNS and certificates")}>
      {directory.setup_available && (directory.mode !== "directory" || directory.state !== "connected") &&
        <button className="btn primary" onClick={() => setup.start(() => api.post<Job>("/api/directory/setup", {}))}>
          {t("Set up Grethel Labs Directory")}
        </button>}
      {setup.dialog}
      <div className="stack">
        <DirectoryVm directory={directory} start={(make) => setup.start(make)} />
        <DirectoryAccount directory={directory} reload={() => { reloadDirectory(); reload(); }} />
        <DirectoryConnection reload={() => { reloadDirectory(); reload(); }} />
      </div>
    </Card>}
    </>
  );
}
