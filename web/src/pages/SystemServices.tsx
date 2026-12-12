import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { TaskSteps, useTask, type Task } from "./AddHost";
import { SystemApprovals } from "../components/SystemApprovals";
import { Copy } from "../components/Copy";
import { Card, Dialog, Loading, Pill, useJobFlow } from "../components/ui";
import { href, useCan, useData, useT } from "../lib";

type Provider = "builtin" | "managed" | "external" | "none" | "planned";
const providerOrder: Provider[] = ["builtin", "managed", "external", "none", "planned"];
type Slot = {
  slot: string; title: string; provider: Provider; detail: string; link: string;
  applications: { id: string; name: string; host_name: string | null; state: string; in_use: boolean }[];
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

type Person = { user: string; name: string; locked: boolean; groups: string[]; protected: boolean };
type People = { people: Person[]; groups: { name: string; description: string; members: string[] }[]; truncated: boolean };

/** The Directory's people and groups. Every change is a job; a first password is shown once. */
function DirectoryPeople() {
  const t = useT();
  // Read from the Directory itself: only again after a job, not on every tick.
  const { data, error } = useData<People>("/api/directory/people", ["job"]);
  const flow = useJobFlow();
  const [secret, setSecret] = useState<{ user: string; password: string } | null>(null);
  const [message, setMessage] = useState("");
  const change = (body: Record<string, string>) => flow.start(() => api.post<Job>("/api/directory/people", body));
  if (error) return <p className="small" role="status">{error}</p>;
  if (!data) return <Loading />;
  const groups = data.groups.map((g) => g.name);
  return <section className="stack" aria-label={t("People and groups")}>
    <h3>{t("People and groups")}</h3>
    <div className="table-wrap" tabIndex={0}><table>
      <thead><tr><th>{t("User name")}</th><th>{t("Name")}</th><th className="hide-sm">{t("Groups")}</th><th>{t("State")}</th><th /></tr></thead>
      <tbody>{data.people.map((p) => (
        <tr key={p.user} data-testid={`person-${p.user}`}>
          <td className="mono">{p.user}</td>
          <td>{p.name}</td>
          <td className="hide-sm small">{p.groups.join(", ") || "–"}</td>
          <td>{p.locked ? <Pill state="stopped">{t("Locked")}</Pill> : <Pill state="ok">{t("Active")}</Pill>}</td>
          <td>{!p.protected && <span className="row small">
            <button className="btn small" onClick={() => change({ op: p.locked ? "unlock" : "lock", user: p.user })}>{p.locked ? t("Unlock") : t("Lock")}</button>
            <button className="btn small" onClick={async () => {
              setMessage("");
              try {
                setSecret(await api.post<{ user: string; password: string }>(`/api/directory/people/${encodeURIComponent(p.user)}/password`, {}));
              } catch (e) {
                setMessage((e as Error).message);
              }
            }}>{t("First password")}</button>
            <select className="field" aria-label={t("Group of {user}", { user: p.user })} defaultValue="" onChange={(e) => {
              const [op, group] = e.currentTarget.value.split(":");
              e.currentTarget.value = "";
              if (group) change({ op, user: p.user, group });
            }}>
              <option value="">{t("Groups …")}</option>
              {groups.filter((g) => !p.groups.includes(g)).map((g) => <option key={`j${g}`} value={`join:${g}`}>{t("Add to {group}", { group: g })}</option>)}
              {p.groups.map((g) => <option key={`l${g}`} value={`leave:${g}`}>{t("Remove from {group}", { group: g })}</option>)}
            </select>
          </span>}</td>
        </tr>
      ))}</tbody>
    </table></div>
    {data.truncated && <p className="small muted">{t("The Directory has more people than shown here. Use FreeIPA's own interface for the rest.")}</p>}
    <details><summary>{t("Add a person")}</summary>
      <form className="stack" onSubmit={(event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const fields = new FormData(form);
        change({
          op: "add", user: String(fields.get("user")).trim().toLowerCase(),
          first: String(fields.get("first")).trim(), last: String(fields.get("last")).trim(),
        });
        form.reset();
      }}>
        <p className="small">{t("The person has no password at first. Ask for a first one afterwards and hand it over; the Directory asks them to choose their own at the first sign-in.")}</p>
        <label className="lbl">{t("User name")}<input className="field" name="user" required maxLength={32} pattern="[a-z_][a-z0-9_.\-]*" autoComplete="off" /></label>
        <label className="lbl">{t("First name")}<input className="field" name="first" required maxLength={64} /></label>
        <label className="lbl">{t("Last name")}<input className="field" name="last" required maxLength={64} /></label>
        <button className="btn primary">{t("Add a person")}</button>
      </form>
    </details>
    {message && <p role="status">{message}</p>}
    {flow.dialog}
    <Dialog open={secret !== null} onClose={() => setSecret(null)} title={t("First password for {user}", { user: secret?.user ?? "" })}
      footer={<button className="btn primary" onClick={() => setSecret(null)}>{t("I handed it over")}</button>}>
      <div className="stack" data-testid="first-password">
        <p className="small">{t("Copy it now. It cannot be shown again. The person chooses their own password at the first sign-in.")}</p>
        {secret && <Copy value={secret.password} label={t("First password")} />}
      </div>
    </Dialog>
  </section>;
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
      <DirectoryAccount directory={directory} reload={() => { reloadDirectory(); reload(); }} />
      {directory.account && directory.state === "connected" && <DirectoryPeople />}
      <DirectoryConnection reload={() => { reloadDirectory(); reload(); }} />
    </Card>}
    </>
  );
}
