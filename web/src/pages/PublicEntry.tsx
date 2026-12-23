import { useState } from "react";
import { api, type Job } from "../api";
import { Card, Dialog, Empty, Loading, Pill, useJobFlow } from "../components/ui";
import { href, useCan, useData, useLang, useT, useTn } from "../lib";

type Entry = {
  workload: string; name: string; host: string; host_name: string; address: string; state: string;
  acme_directory: string; lets_encrypt: boolean; acme_email: string; own_root: boolean; public_addresses: string[];
  image: string; own_image: boolean; caddy_version: string;
};
type EntryState = {
  provider: "none" | "managed" | "external";
  entries: Entry[];
  can_add: boolean;
  stale: boolean;
  publications: number;
  hosts: { id: string; name: string; address: string }[];
  default_directory: string;
  default_image: string;
};
type Seen = {
  checked_at: string | null; addresses: string[]; dns_ok: boolean | null; serving: boolean | null;
  certificate_until: string | null; certificate_issuer: string; requests: number | null; error: string;
};
// A link among other words is told apart by more than its colour.
const IN_TEXT = { textDecoration: "underline", textUnderlineOffset: 2 } as const;

type Kind = "workload" | "guest" | "host" | "address";
type Protocol = "http" | "tcp" | "udp";
type EndpointDoc = { kind: Kind; port: number; workload: string | null; service: string | null; guest: string | null; host: string | null; address: string | null; via: string | null };
export type PublicEntryRow = {
  id: string; hostname: string; url?: string; workload_id: string | null; workload_name?: string;
  service: string | null; port: number | null; target: string; proxy_host: string; public: boolean;
  access: string[]; certificate: "acme" | "internal"; state: "live" | "withdrawn"; status: Seen;
  endpoint?: EndpointDoc; protocol?: Protocol; public_port?: number | null; target_name?: string;
  sign_in?: SignInState;
  paths?: PathRule[]; path_groups?: string[]; undecided_paths?: ClosedPath[];
  upstream_https?: boolean; upstream_trust?: { check: string } | null; target_check?: string;
};
/** What a published name does with a path and everything below it. */
type PathMode = "blocked" | "sign_in" | "open";
type PathRule = { path: string; mode: PathMode };
/** A path the application's adapter wants closed under a public name. */
type ClosedPath = { path: string; label: string };
type Check = { id: string; ok: boolean; text: string; todo: string; blocking: boolean };
type SignInState = { mode: "none" | "required"; groups: string[] };
type SignInGroups = { listed: boolean; groups: string[]; provider: string };
type Offered = { service: string; port: number; exposure: string; hostname: string | null; closed_paths?: ClosedPath[] };
type OfApp = { provider: EntryState["provider"]; is_entry: boolean; ports: Offered[]; publications: PublicEntryRow[] };
type Start = (create: () => Promise<Job>) => void;

/** One public entry: where it leads, who may open it, and what OpsTend last saw. */
export function PublicEntryLine({ row, external, start }: { row: PublicEntryRow; external?: boolean; start?: Start }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const s = row.status;
  const live = row.state === "live";
  const until = s.certificate_until ? new Date(s.certificate_until).toLocaleDateString(lang) : null;
  const layer4 = row.protocol === "tcp" || row.protocol === "udp";
  const signedIn = !layer4 && row.sign_in?.mode === "required";
  const [changing, setChanging] = useState(false);
  const [limiting, setLimiting] = useState(false);
  const [closing, setClosing] = useState(false);
  const [checking, setChecking] = useState(false);
  const overHttps = !layer4 && !external && row.upstream_https === true;
  const ruled = (mode: PathMode) => (row.paths ?? []).filter((r) => r.mode === mode).map((r) => r.path).join(", ");
  const undecided = row.undecided_paths ?? [];
  const where = row.endpoint?.kind === "guest" ? `/guests/${encodeURIComponent(row.endpoint.guest ?? "")}`
    : row.endpoint?.kind === "host" ? `/hosts/${encodeURIComponent(row.endpoint.host ?? "")}` : null;
  return (
    <div className="item small" data-testid={`entry-${layer4 ? `${row.protocol}-${row.public_port}` : row.hostname}`}>
      <div className="row between">
        <b className="mono" style={{ overflowWrap: "anywhere" }}>
          {layer4 ? `${row.hostname}:${row.public_port} (${row.protocol?.toUpperCase()})`
            : live ? <a href={`https://${row.hostname}`} target="_blank" rel="noreferrer">{row.hostname}</a> : row.hostname}
        </b>
        {!live ? <Pill state="unknown">{t("withdrawn")}</Pill>
          : row.public && signedIn ? <span className="pill ok plain">{t("sign-in")}</span>
          : row.public ? <span className="pill warn plain">{t("open to everyone")}</span>
            : <span className="pill ok plain">{t("limited")}</span>}
      </div>
      <span className="muted" style={{ overflowWrap: "anywhere" }}>
        {row.workload_id ? <a style={IN_TEXT} href={href(`/apps/${row.workload_id}`)}>{row.workload_name ?? row.workload_id}</a>
          : where ? <a style={IN_TEXT} href={href(where)}>{row.target_name}</a> : row.target_name ?? row.workload_name}
        {" · "}<span className="mono">{row.target}</span>
        {!row.public && row.access.length > 0 && <> · {t("only for {ranges}", { ranges: row.access.join(", ") })}</>}
        {signedIn && <> · {row.sign_in?.groups.length ? t("sign-in first, only for {groups}", { groups: row.sign_in.groups.join(", ") }) : t("sign-in first")}</>}
        {ruled("blocked") && <> · {t("blocked: {paths}", { paths: ruled("blocked") })}</>}
        {ruled("sign_in") && <> · {row.path_groups?.length ? t("sign-in only at {paths}, for {groups}", { paths: ruled("sign_in"), groups: row.path_groups.join(", ") }) : t("sign-in only at {paths}", { paths: ruled("sign_in") })}</>}
      </span>
      {live && undecided.length > 0 && <div className="banner warn small" data-testid="undecided-paths">{t("Open under this name: {paths}. The application's adapter suggests blocking that; nobody has decided yet. Choose under Paths.", { paths: undecided.map((c) => `${c.path} (${c.label})`).join(", ") })}</div>}
      {overHttps && row.upstream_trust && row.upstream_trust.check !== "none" && <span className="muted" style={{ overflowWrap: "anywhere" }} data-testid="target-check">{t("Certificate of the target: {how}", { how: row.target_check ?? "" })}</span>}
      {overHttps && (!row.upstream_trust || row.upstream_trust.check === "none") && <div className="banner warn small" data-testid="target-check">{row.upstream_trust ? t("The certificate of the target is not checked: somebody chose that.") : t("The certificate of the target is not checked, and nobody has decided yet. Choose under Target.")}</div>}
      {live && external && ruled("blocked") && <span>{t("It must refuse these paths itself: {paths}.", { paths: ruled("blocked") })}</span>}
      {live && external && <span>{t("Your reverse proxy must send {name} to {target}.", { name: row.hostname, target: row.target })}</span>}
      {live && !external && s.checked_at && (
        <span className="row" style={{ flexWrap: "wrap" }}>
          {s.dns_ok === true && <Pill state="ok">{t("DNS points to the entry")}</Pill>}
          {s.dns_ok === false && <Pill state="failed">{t("DNS does not point to the entry")}</Pill>}
          {s.serving && until && <Pill state="ok">{t("Certificate valid until {date}", { date: until })}</Pill>}
          {s.serving && layer4 && <Pill state="ok">{t("forwarded by the entry's host")}</Pill>}
          {s.serving === false && <Pill state="failed">{t("does not answer")}</Pill>}
          {s.requests != null && <span className="muted">{tn("{n} request since it was published", "{n} requests since it was published", s.requests, { n: s.requests })}</span>}
        </span>
      )}
      {live && !external && !s.checked_at && <span className="muted">{t("Not looked at yet.")}</span>}
      {live && s.serving && s.certificate_issuer && <span className="muted" style={{ overflowWrap: "anywhere" }}>{row.certificate === "internal" ? t("Certificate from Caddy's own authority: devices must trust it.") : s.certificate_issuer}</span>}
      {live && s.error && <div className="banner warn small">{s.error}</div>}
      {start && (
        <div className="row">
          {live
            ? <button className="btn small" onClick={() => start(() => api.post<Job>(`/api/publications/${row.id}/withdraw`))} title={t("The name stops answering; the entry is kept and can be published again.")}>{t("Withdraw")}</button>
            : <button className="btn small" onClick={() => start(() => api.post<Job>(`/api/publications/${row.id}/restore`))}>{t("Publish again")}</button>}
          {live && !layer4 && !external && <button className="btn small" onClick={() => setChanging(!changing)}>{t("Sign-in")}</button>}
          {!external && <button className="btn small" onClick={() => setLimiting(!limiting)}>{t("Access")}</button>}
          {!layer4 && <button className="btn small" onClick={() => setClosing(!closing)}>{t("Paths")}</button>}
          {overHttps && <button className="btn small" onClick={() => setChecking(!checking)}>{t("Target")}</button>}
          <button className="btn small danger" onClick={() => start(() => api.del<Job>(`/api/publications/${row.id}`))}>{t("Remove")}</button>
        </div>
      )}
      {start && changing && <ChangeSignIn row={row} start={start} onDone={() => setChanging(false)} />}
      {start && limiting && <ChangeAccess row={row} start={start} onDone={() => setLimiting(false)} />}
      {start && checking && <ChangeTargetCheck row={row} start={start} onDone={() => setChecking(false)} />}
      {start && closing && <ChangePaths row={row} external={external} start={start} onDone={() => setClosing(false)} />}
    </div>
  );
}

/** Another sign-in in front of a live web entry: a job. */
function ChangeSignIn({ row, start, onDone }: { row: PublicEntryRow; start: Start; onDone: () => void }) {
  const t = useT();
  const [choice, setChoice] = useState<SignInState>(row.sign_in ?? { mode: "none", groups: [] });
  return (
    <form className="stack" data-testid="change-sign-in" onSubmit={(e) => {
      e.preventDefault();
      onDone();
      start(() => api.put<Job>(`/api/publications/${row.id}/sign-in`, choice));
    }}>
      <SignInChoice value={choice} onChange={setChoice} name={`sign-in-${row.id}`} />
      <div className="row">
        <button className="btn primary small">{t("Prepare")}</button>
        <button type="button" className="btn small" onClick={onDone}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

/** Other address ranges that may open a published name, or everyone: a job. Shows who may
 * open it before and after; the same choices as publishing are asked again. */
function ChangeAccess({ row, start, onDone }: { row: PublicEntryRow; start: Start; onDone: () => void }) {
  const t = useT();
  const layer4 = row.protocol === "tcp" || row.protocol === "udp";
  const guarded = !layer4 && row.sign_in?.mode === "required";
  const [limited, setLimited] = useState(row.access.length > 0);
  const [ranges, setRanges] = useState(row.access.join(", "));
  const [openChoice, setOpenChoice] = useState(false);
  const [adminChoice, setAdminChoice] = useState(false);
  const after = limited ? ranges.split(/[\s,]+/).filter(Boolean) : [];
  const port = row.endpoint?.port ?? row.port ?? 0;
  const admin = ADMIN_PORTS.includes(port) && !limited && !guarded;
  const who = (list: string[]) => list.length ? t("only {ranges}", { ranges: list.join(", ") }) : t("everyone");
  const name = `access-${row.id}`;
  return (
    <form className="stack" data-testid="change-access" onSubmit={(e) => {
      e.preventDefault();
      onDone();
      start(() => api.put<Job>(`/api/publications/${row.id}/access`, {
        access: after, open_to_everyone: layer4 && !limited && openChoice, admin_port_ok: admin && adminChoice,
      }));
    }}>
      <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
        <legend className="lbl">{t("Who may open it?")}</legend>
        <label className="chk"><input type="radio" name={`${name}-mode`} checked={!limited} onChange={() => setLimited(false)} />{t("Everyone who knows the name")}</label>
        <label className="chk"><input type="radio" name={`${name}-mode`} checked={limited} onChange={() => setLimited(true)} />{t("Only these address ranges")}</label>
        {limited && <input className="field mono" name={`${name}-ranges`} placeholder="198.51.100.0/24, 10.213.0.0/24" value={ranges} onChange={(e) => setRanges(e.target.value)} required />}
        {layer4 && !limited && <label className="chk"><input type="checkbox" name={`${name}-open`} checked={openChoice} onChange={(e) => setOpenChoice(e.target.checked)} required />{t("Yes, this port is open to everyone on the internet.")}</label>}
        {admin && <label className="chk"><input type="checkbox" name={`${name}-admin`} checked={adminChoice} onChange={(e) => setAdminChoice(e.target.checked)} required />{t("Port {port} administers a machine. Yes, publish it to everyone without a sign-in in front.", { port })}</label>}
      </fieldset>
      <div className="stack small" data-testid="access-before-after">
        <span>{t("Before: {who}", { who: who(row.access) })}</span>
        <span>{t("After: {who}", { who: who(after) })}</span>
        {!limited && !layer4 && !guarded && <span className="muted">{t("Nobody is asked to sign in in front of it.")}</span>}
      </div>
      <div className="row">
        <button className="btn primary small">{t("Prepare")}</button>
        <button type="button" className="btn small" onClick={onDone}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

/** Which paths of a published name are blocked, or ask for sign-in: a job. */
function ChangePaths({ row, external, start, onDone }: { row: PublicEntryRow; external?: boolean; start: Start; onDone: () => void }) {
  const t = useT();
  const undecided = row.undecided_paths ?? [];
  const [rules, setRules] = useState<PathRule[]>([...(row.paths ?? []), ...undecided.map((c) => ({ path: c.path, mode: "blocked" as const }))]);
  const [groups, setGroups] = useState(row.path_groups ?? []);
  return (
    <form className="stack" data-testid="change-paths" onSubmit={(e) => {
      e.preventDefault();
      onDone();
      start(() => api.put<Job>(`/api/publications/${row.id}/paths`, { paths: rules, path_groups: asksSignIn(rules) ? groups : [] }));
    }}>
      <PathsChoice rules={rules} onRules={setRules} groups={groups} onGroups={setGroups} closed={undecided}
        askable={!external && row.sign_in?.mode !== "required"} name={`paths-${row.id}`} />
      <div className="row">
        <button className="btn primary small">{t("Prepare")}</button>
        <button type="button" className="btn small" onClick={onDone}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

/** How the certificate of a target that speaks HTTPS is checked: a job. */
function ChangeTargetCheck({ row, start, onDone }: { row: PublicEntryRow; start: Start; onDone: () => void }) {
  const t = useT();
  const [check, setCheck] = useState<TargetCheck>({ check: row.upstream_trust?.check === "none" ? "none" : "verify", authority: "" });
  return (
    <form className="stack" data-testid="change-target-check" onSubmit={(e) => {
      e.preventDefault();
      onDone();
      start(() => api.put<Job>(`/api/publications/${row.id}/target-certificate`, { check: check.check, authority: check.check === "verify" ? check.authority : "" }));
    }}>
      <TargetCheckChoice value={check} onChange={setCheck} name={`target-${row.id}`} />
      <div className="row">
        <button className="btn primary small">{t("Prepare")}</button>
        <button type="button" className="btn small" onClick={onDone}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

type TargetCheck = { check: "verify" | "none"; authority: string };
function TargetCheckChoice({ value, onChange, name }: { value: TargetCheck; onChange: (v: TargetCheck) => void; name: string }) {
  const t = useT();
  return (
    <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
      <legend className="lbl">{t("Certificate of the target")}</legend>
      <label className="chk"><input type="radio" name={name} checked={value.check === "verify"} onChange={() => onChange({ ...value, check: "verify" })} />{t("Check it: OpsTend reads it now, and the preview shows its fingerprint")}</label>
      <label className="chk"><input type="radio" name={name} checked={value.check === "none"} onChange={() => onChange({ ...value, check: "none" })} />{t("Do not check it: whoever answers at this address in the network gets the requests")}</label>
      {value.check === "verify" && (
        <label className="lbl">{t("Certificate of the authority that issues it (PEM, optional)")}
          <textarea className="field mono" name={`${name}-authority`} rows={3} value={value.authority} onChange={(e) => onChange({ ...value, authority: e.target.value })} />
          <span className="help">{t("With it, a renewed certificate needs no new confirmation.")}</span>
        </label>
      )}
    </fieldset>
  );
}

const asksSignIn = (rules: PathRule[]) => rules.some((r) => r.mode === "sign_in");
/** The paths the adapter wants closed, blocked, before the rules a person added. */
const withClosed = (rules: PathRule[], closed: ClosedPath[]) =>
  [...closed.filter((c) => !rules.some((r) => r.path === c.path)).map((c) => ({ path: c.path, mode: "blocked" as const })), ...rules];

/** One line per path: blocked, only after sign-in, or open. `askable`: a path can ask for
 * sign-in on its own (OpsTend runs the entry, and the name does not ask as a whole). */
function PathsChoice({ rules, onRules, groups, onGroups, closed, askable, name }: {
  rules: PathRule[]; onRules: (v: PathRule[]) => void; groups: string[]; onGroups: (v: string[]) => void;
  closed: ClosedPath[]; askable: boolean; name: string;
}) {
  const t = useT();
  const { data } = useData<SignInGroups>("/api/publications/sign-in-groups", []);
  const [typed, setTyped] = useState(groups.join(", "));
  const canAsk = askable && !!data?.provider;
  const change = (i: number, rule: Partial<PathRule>) => onRules(rules.map((r, n) => (n === i ? { ...r, ...rule } : r)));
  return (
    <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
      <legend className="lbl">{t("Paths with a rule of their own")}</legend>
      <span className="help">{t("A blocked path is not reachable under this name, nor is anything below it. In the local network the application stays as it is.")}</span>
      {rules.map((r, i) => {
        const known = closed.find((c) => c.path === r.path);
        return (
          <div key={i} className="row" style={{ flexWrap: "wrap" }}>
            {known ? <span><span className="mono">{r.path}</span> · {known.label}</span>
              : <input className="field mono" style={{ flex: "1 1 8rem", minWidth: 0 }} name={`${name}-path-${i}`} aria-label={t("Path")} placeholder="/admin" value={r.path} onChange={(e) => change(i, { path: e.target.value })} required />}
            <select className="field" style={{ flex: "1 1 10rem", minWidth: 0 }} name={`${name}-mode-${i}`} aria-label={t("What happens at {path}", { path: r.path })} value={r.mode} onChange={(e) => change(i, { mode: e.target.value as PathMode })}>
              <option value="blocked">{t("Blocked")}</option>
              {(canAsk || r.mode === "sign_in") && <option value="sign_in">{t("Only after sign-in")}</option>}
              <option value="open">{t("Open")}</option>
            </select>
            {!known && <button type="button" className="btn small" onClick={() => onRules(rules.filter((_, n) => n !== i))}>{t("Remove")}</button>}
          </div>
        );
      })}
      {asksSignIn(rules) && (
        <label className="lbl">{t("Only these groups (optional)")}
          <input className="field mono" name={`${name}-groups`} placeholder="family, ops" value={typed}
            onChange={(e) => { setTyped(e.target.value); onGroups(e.target.value.split(/[\s,]+/).filter(Boolean).map((g) => g.toLowerCase())); }} />
        </label>
      )}
      <div><button type="button" className="btn small" onClick={() => onRules([...rules, { path: "", mode: "blocked" }])}>{t("Add a path")}</button></div>
    </fieldset>
  );
}

/** Sign in first or not, and which groups may pass. Without a sign-in service, says what to install. */
function SignInChoice({ value, onChange, name }: { value: SignInState; onChange: (v: SignInState) => void; name: string }) {
  const t = useT();
  const { data } = useData<SignInGroups>("/api/publications/sign-in-groups", []);
  const [typed, setTyped] = useState(value.groups.join(", "));
  if (!data) return <Loading />;
  if (!data.provider && value.mode === "none") {
    return <p className="help">{t("Nobody is asked to sign in in front of it: no sign-in service runs. Install Users and sign-in under System services to ask people to sign in here; otherwise the application does that itself.")}</p>;
  }
  const groups = (text: string) => text.split(/[\s,]+/).filter(Boolean).map((g) => g.toLowerCase());
  return (
    <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
      <legend className="lbl">{t("Sign in first?")}</legend>
      <label className="chk"><input type="radio" name={`${name}-mode`} checked={value.mode === "required"} onChange={() => onChange({ mode: "required", groups: groups(typed) })} />{t("Yes, people sign in at {provider} first", { provider: data.provider || t("the sign-in service") })}</label>
      <label className="chk"><input type="radio" name={`${name}-mode`} checked={value.mode === "none"} onChange={() => onChange({ mode: "none", groups: [] })} />{t("No, the application asks for sign-in itself or needs none")}</label>
      {value.mode === "required" && (
        <label className="lbl">{t("Only these groups (optional)")}
          <input className="field mono" name={`${name}-groups`} list={data.listed ? `${name}-known` : undefined} placeholder="family, ops" value={typed}
            onChange={(e) => { setTyped(e.target.value); onChange({ mode: "required", groups: groups(e.target.value) }); }} />
          {data.listed && <datalist id={`${name}-known`}>{data.groups.map((g) => <option key={g} value={g} />)}</datalist>}
          <span className="help">{data.listed ? t("Groups of the sign-in service: {groups}. Empty: everyone who can sign in.", { groups: data.groups.join(", ") || "-" }) : t("Names of groups in the sign-in service, separated by commas. Empty: everyone who can sign in.")}</span>
        </label>
      )}
    </fieldset>
  );
}

/** The sign-in of a new web entry: unless chosen, OpsTend asks people to sign in first
 * when the name is open to everyone and a sign-in service runs. */
function SignInDefault({ limited, value, onChange, name }: { limited: boolean; value: SignInState | null; onChange: (v: SignInState) => void; name: string }) {
  const { data } = useData<SignInGroups>("/api/publications/sign-in-groups", []);
  if (!data) return null;
  const shown = value ?? { mode: data.provider && !limited ? "required" : "none", groups: [] };
  return <SignInChoice value={shown} onChange={onChange} name={name} />;
}

/** Every public entry of the fleet; shown on the network page and in the settings. */
export function PublicEntries({ manage }: { manage?: boolean }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const [publishing, setPublishing] = useState(false);
  const { data: rows } = useData<PublicEntryRow[]>("/api/publications");
  const { data: state } = useData<EntryState>("/api/public-entry");
  if (!rows || !state) return <Loading />;
  return (
    <Card title={t("Public entries")} sub={t("What is reachable from outside under a host name, and who may open it.")} flush
      action={!manage ? <a className="btn small" href={href("/settings?tab=entry")}>{t("Public access")}</a>
        : canAct && state.provider !== "none" && <button className="btn small" data-testid="publish" onClick={() => setPublishing(true)}>{t("Publish")}</button>}>
      {publishing && <PublishDialog managed={state.provider === "managed"} onClose={() => setPublishing(false)} start={flow.start} />}
      {state.provider === "none" && <div className="item small muted">{t("There is no public entry: nothing is published, and applications are reachable in the local network only.")}</div>}
      {state.provider !== "none" && rows.length === 0 && <Empty>{t("Nothing is published. Publish an application, a virtual machine, a host or an address here, or add a public entry on an application's page.")}</Empty>}
      {rows.map((p) => <PublicEntryLine key={p.id} row={p} external={state.provider === "external"} start={manage && canAct ? flow.start : undefined} />)}
      {flow.dialog}
    </Card>
  );
}

/** The slot "public access": nothing, Caddy run by OpsTend, or a reverse proxy of your own. */
export function PublicEntrySettings() {
  const t = useT();
  const isAdmin = useCan("admin");
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data, error, reload } = useData<EntryState>("/api/public-entry");
  const [note, setNote] = useState<string | null>(null);
  if (error) return <div className="banner warn">{error}</div>;
  if (!data) return <Loading />;
  const what = {
    none: t("Nothing is published"),
    managed: t("Caddy, run by OpsTend"),
    external: t("Your own reverse proxy"),
  }[data.provider];
  async function external(enabled: boolean) {
    setNote(null);
    try {
      await api.put("/api/public-entry/external", { enabled });
      reload();
    } catch (e) {
      setNote(String((e as Error).message));
    }
  }
  return (
    <>
      <Card title={t("Public access")} sub={t("How applications become reachable under a host name over HTTPS. The entry is the one place open to the outside; everything behind it stays sealed in.")}>
        <div className="stack">
          <b data-testid="entry-provider">{what}</b>
          <p className="small muted">{t("An entry is open to everyone, limited to address ranges, or asks people to sign in first at the service Users and sign-in. Without that service, the application asks for sign-in itself.")}</p>
          {data.provider === "none" && <p className="small">{t("An application with a port for the public is reachable in the local network only, until an entry exists.")}</p>}
          {data.provider === "external" && <p className="small">{t("OpsTend lists for each public entry the host name and where to send its requests, and counts those applications as reached from the internet. Certificates and routes are yours.")}</p>}
          {data.entries.map((e) => (
            <div key={e.workload} className="stack small" data-testid={`entry-node-${e.host_name}`} style={{ borderTop: "1px solid var(--line)", paddingTop: 10 }}>
              <div className="row between"><b><a style={IN_TEXT} href={href(`/apps/${e.workload}`)}>{e.name}</a> · {e.host_name}</b><Pill state={e.state}>{t(e.state)}</Pill></div>
              <span className="muted" style={{ overflowWrap: "anywhere" }}>{t("Certificates from {authority}", { authority: e.lets_encrypt ? "Let's Encrypt" : e.acme_directory })}{e.own_root ? ` · ${t("with its own root certificate")}` : ""}</span>
              <span className="muted">{e.public_addresses.length
                ? t("Host names must point to {addresses}.", { addresses: e.public_addresses.join(", ") })
                : t("Host names must point to {addresses}.", { addresses: e.address })}</span>
              <span className="muted" data-testid={`entry-image-${e.host_name}`} style={{ overflowWrap: "anywhere" }}>
                Caddy {e.caddy_version} · {e.own_image ? t("your own image") : t("the image OpsTend provides")}
                {e.own_image && <> · <span className="mono">{e.image}</span></>}
              </span>
              {e.own_image && <span className="muted">{t("OpsTend offers no updates for an image of your own: a newer one is your choice.")}</span>}
              {isAdmin && <EntryImage entry={e} start={flow.start} />}
              {isAdmin && <div className="row"><button className="btn small danger" onClick={() => flow.start(() => api.del<Job>(`/api/public-entry/${e.workload}`))}>{t("Remove this entry")}</button></div>}
            </div>
          ))}
          {data.stale && data.provider === "managed" && <div className="banner warn small">{t("The entry does not serve what is stored yet. OpsTend brings it up to date by itself; you can also do it now.")}</div>}
          {note && <div className="banner warn small">{note}</div>}
          <div className="row">
            {data.provider === "managed" && canAct && <button className="btn" onClick={() => flow.start(() => api.post<Job>("/api/public-entry/apply"))}>{t("Check and load the configuration again")}</button>}
            {data.provider === "none" && isAdmin && <button className="btn" onClick={() => external(true)}>{t("I run a reverse proxy myself")}</button>}
            {data.provider === "external" && isAdmin && <button className="btn" onClick={() => external(false)}>{t("I no longer run a reverse proxy myself")}</button>}
          </div>
        </div>
      </Card>
      {isAdmin && data.provider !== "external" && data.can_add && <RunEntry state={data} start={flow.start} />}
      <PublicEntries manage />
      {flow.dialog}
    </>
  );
}

const IMAGE_EXAMPLE = "registry.example.org/caddy@sha256:…";

/** Run an entry from an image of your own, another one, or OpsTend's again. */
function EntryImage({ entry, start }: { entry: Entry; start: Start }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [image, setImage] = useState("");
  const use = (chosen: string) => start(() => api.put<Job>(`/api/public-entry/${entry.workload}/image`, { image: chosen }));
  if (!open) return <div className="row"><button className="btn small" onClick={() => setOpen(true)}>{t("Change the image")}</button></div>;
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); use(image.trim()); }}>
      <label className="lbl">{t("Image, named by its digest")}
        <input className="field mono" name="entry-new-image" placeholder={IMAGE_EXAMPLE} value={image} onChange={(e) => setImage(e.target.value)} required />
        <span className="help">{t("Before anything changes, OpsTend checks on the entry's host that the image contains Caddy 2 and that Caddy in it accepts the configuration OpsTend writes. Updates of this image are yours.")}</span>
      </label>
      <div className="row">
        <button className="btn primary small">{t("Prepare")}</button>
        {entry.own_image && <button type="button" className="btn small" onClick={() => use("")}>{t("Use the image OpsTend provides")}</button>}
        <button type="button" className="btn small" onClick={() => setOpen(false)}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

function RunEntry({ state, start }: { state: EntryState; start: Start }) {
  const t = useT();
  const second = state.entries.length > 0;
  const [host, setHost] = useState("");
  const [own, setOwn] = useState(false);
  const [directory, setDirectory] = useState("");
  const [root, setRoot] = useState("");
  const [email, setEmail] = useState("");
  const [addresses, setAddresses] = useState("");
  const [ownImage, setOwnImage] = useState(false);
  const [image, setImage] = useState("");
  const chosen = state.hosts.find((h) => h.id === (host || state.hosts[0]?.id));
  const body = () => ({
    host: chosen?.id,
    ...(!second && ownImage ? { image: image.trim() } : {}),
    ...(second ? {} : { acme_directory: own && directory ? directory.trim() : state.default_directory, acme_root: own ? root : "", acme_email: email.trim() }),
    public_addresses: addresses.split(/[\s,]+/).filter(Boolean),
  });
  return (
    <Card title={second ? t("Run a second entry") : t("Run the public entry")}
      sub={second
        ? t("A second entry on another host serves the same names with certificates of the same authority, so one host may fail.")
        : t("OpsTend runs Caddy on a host you choose: it answers on ports 80 and 443 there, gets the certificates and sends each name to its application - one job you approve.")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); start(() => api.post<Job>("/api/public-entry", body())); }}>
        <label className="lbl">{t("Entry host")}
          <select className="field" name="entry-host" value={chosen?.id ?? ""} onChange={(e) => setHost(e.target.value)}>
            {state.hosts.map((h) => <option key={h.id} value={h.id}>{h.name} ({h.address})</option>)}
          </select>
          <span className="help">{t("At home: forward TCP ports 80 and 443 on your router to this host. A host with a public address elsewhere needs nothing more; it reaches your applications through OpsTend's VPN.")}</span>
        </label>
        {!second && (
          <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
            <legend className="lbl">{t("Who issues the certificates?")}</legend>
            <label className="chk"><input type="radio" name="entry-ca" checked={!own} onChange={() => setOwn(false)} />Let's Encrypt</label>
            <span className="help">{t("Free certificates every browser trusts. The names must be reachable from the internet.")}</span>
            <label className="chk"><input type="radio" name="entry-ca" checked={own} onChange={() => setOwn(true)} />{t("Another authority that speaks ACME")}</label>
            <span className="help">{t("For example your own step-ca. Give the address of its ACME directory and, if devices do not know it, its root certificate.")}</span>
          </fieldset>
        )}
        {!second && own && (
          <>
            <label className="lbl">{t("ACME directory")}<input className="field mono" name="entry-directory" placeholder="https://ca.example.org/acme/acme/directory" value={directory} onChange={(e) => setDirectory(e.target.value)} required /></label>
            <label className="lbl">{t("Root certificate (PEM)")}<textarea className="field mono" name="entry-root" rows={4} value={root} onChange={(e) => setRoot(e.target.value)} /></label>
          </>
        )}
        {!second && <label className="lbl">{t("Contact e-mail (optional)")}<input className="field" type="email" name="entry-email" value={email} onChange={(e) => setEmail(e.target.value)} /><span className="help">{t("The authority writes to it before a certificate runs out.")}</span></label>}
        {!second && (
          <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
            <legend className="lbl">{t("Which Caddy runs?")}</legend>
            <label className="chk"><input type="radio" name="entry-image-choice" checked={!ownImage} onChange={() => setOwnImage(false)} />{t("The image OpsTend provides")}</label>
            <span className="help">{t("The official Caddy image. OpsTend keeps it up to date.")}</span>
            <label className="chk"><input type="radio" name="entry-image-choice" checked={ownImage} onChange={() => setOwnImage(true)} />{t("An image of my own")}</label>
            <span className="help">{t("For example Caddy built with plugins, or a copy in your own registry.")}</span>
          </fieldset>
        )}
        {!second && ownImage && (
          <label className="lbl">{t("Image, named by its digest")}
            <input className="field mono" name="entry-image" placeholder={IMAGE_EXAMPLE} value={image} onChange={(e) => setImage(e.target.value)} required />
            <span className="help">{t("Before anything changes, OpsTend checks on the entry's host that the image contains Caddy 2 and that Caddy in it accepts the configuration OpsTend writes. Updates of this image are yours.")}</span>
          </label>
        )}
        <label className="lbl">{t("Public address of this entry (optional)")}
          <input className="field mono" name="entry-addresses" placeholder="203.0.113.7" value={addresses} onChange={(e) => setAddresses(e.target.value)} />
          <span className="help">{t("The address the internet reaches this entry at, usually your router's. With it OpsTend can check that a host name points to the right place.")}</span>
        </label>
        <div><button className="btn primary" disabled={!chosen}>{t("Prepare")}</button></div>
        {!state.hosts.length && <p className="small muted">{t("No free Linux host that OpsTend manages.")}</p>}
      </form>
    </Card>
  );
}

/** On an application's page: its public entries, and adding one. */
export function AppPublicEntries({ workload, canAct, start }: { workload: string; canAct: boolean; start: Start }) {
  const t = useT();
  const { data } = useData<OfApp>(`/api/workloads/${workload}/publications`);
  if (!data || data.is_entry) return null;
  if (!data.ports.length && !data.publications.length) return null;
  return (
    <Card title={t("Public entries")} sub={t("Host names under which this application is reachable through the public entry.")} flush>
      {data.provider === "none" && (
        <div className="item small" data-testid="no-entry">
          <span>{t("There is no public entry: this application is reachable in the local network only.")}</span>
          <span><a style={IN_TEXT} href={href("/settings?tab=entry")}>{t("Set up public access")}</a></span>
        </div>
      )}
      {data.publications.map((p) => <PublicEntryLine key={p.id} row={p} external={data.provider === "external"} start={canAct ? start : undefined} />)}
      {data.provider !== "none" && data.publications.length === 0 && <div className="item small muted">{t("Not published.")}</div>}
      {data.provider !== "none" && canAct && data.ports.length > 0 && <AddEntry workload={workload} ports={data.ports} managed={data.provider === "managed"} start={start} />}
    </Card>
  );
}

function AddEntry({ workload, ports, managed, start }: { workload: string; ports: Offered[]; managed: boolean; start: Start }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [port, setPort] = useState(0);
  const [hostname, setHostname] = useState(ports[0]?.hostname ?? "");
  const [limited, setLimited] = useState(false);
  const [ranges, setRanges] = useState("");
  const [internal, setInternal] = useState(false);
  const [signIn, setSignIn] = useState<SignInState | null>(null);
  const [rules, setRules] = useState<PathRule[]>([]);
  const [pathGroups, setPathGroups] = useState<string[]>([]);
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!open) return <div className="item"><div><button className="btn small" data-testid="add-entry" onClick={() => setOpen(true)}>{t("Add a public entry")}</button></div></div>;
  const chosen = ports[port] ?? ports[0];
  const closed = chosen.closed_paths ?? [];
  const pathRules = withClosed(rules, closed);
  const name = hostname.trim().toLowerCase();
  const certificate = internal ? "internal" : "acme";
  async function check() {
    setError(null);
    try {
      setChecks((await api.post<{ checks: Check[] }>("/api/publications/preflight", { hostname: name, certificate })).checks);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <form className="item stack" onSubmit={(e) => {
      e.preventDefault();
      start(() => api.post<Job>("/api/publications", { workload, service: chosen.service, port: chosen.port, hostname: name, access: limited ? ranges.split(/[\s,]+/).filter(Boolean) : [], certificate, ...(signIn ? { sign_in: signIn } : {}), ...(pathRules.length ? { paths: pathRules, path_groups: asksSignIn(pathRules) ? pathGroups : [] } : {}) }));
    }}>
      {ports.length > 1 && (
        <label className="lbl">{t("Port")}
          <select className="field" name="entry-port" value={port} onChange={(e) => { setPort(Number(e.target.value)); setRules([]); }}>
            {ports.map((p, i) => <option key={`${p.service}:${p.port}`} value={i}>{p.service}:{p.port}</option>)}
          </select></label>
      )}
      <label className="lbl">{t("Host name")}
        <input className="field mono" name="entry-hostname" placeholder="media.example.org" value={hostname} onChange={(e) => { setHostname(e.target.value); setChecks(null); }} required />
        <span className="help">{t("A name of your own domain. Its DNS record must point to the entry before you publish.")}</span>
      </label>
      <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
        <legend className="lbl">{t("Who may open it?")}</legend>
        <label className="chk"><input type="radio" name="entry-access" checked={!limited} onChange={() => setLimited(false)} />{t("Everyone who knows the name")}</label>
        <label className="chk"><input type="radio" name="entry-access" checked={limited} onChange={() => setLimited(true)} />{t("Only these address ranges")}</label>
        {limited && <input className="field mono" name="entry-ranges" placeholder="192.168.1.0/24, 10.213.0.0/24" value={ranges} onChange={(e) => setRanges(e.target.value)} required />}
      </fieldset>
      <SignInDefault limited={limited} value={signIn} onChange={setSignIn} name="entry-sign-in" />
      <PathsChoice rules={pathRules} onRules={setRules} groups={pathGroups} onGroups={setPathGroups} closed={closed} askable={managed && (signIn ? signIn.mode === "none" : limited)} name="entry-paths" />
      <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
        <legend className="lbl">{t("Certificate")}</legend>
        <label className="chk"><input type="radio" name="entry-certificate" checked={!internal} onChange={() => { setInternal(false); setChecks(null); }} />{t("From the entry's certificate authority")}</label>
        <label className="chk"><input type="radio" name="entry-certificate" checked={internal} onChange={() => { setInternal(true); setChecks(null); }} />{t("From Caddy's own authority")}</label>
        <span className="help">{t("Caddy's own authority is for names that are not public. Browsers warn until your devices trust its root certificate.")}</span>
      </fieldset>
      {checks && (
        <div className="stack small" data-testid="preflight">
          {checks.map((c) => (
            <div key={c.id}>
              <div className="row between"><span>{c.text}</span><Pill state={c.ok ? "ok" : c.blocking ? "failed" : "warning"}>{c.ok ? t("passed") : c.blocking ? t("failed") : t("check")}</Pill></div>
              {!c.ok && c.todo && <span className="muted">{c.todo}</span>}
            </div>
          ))}
        </div>
      )}
      {error && <div className="banner warn small">{error}</div>}
      <div className="row">
        <button type="button" className="btn" onClick={check} disabled={!name}>{t("Check the name")}</button>
        <button className="btn primary" disabled={!name}>{t("Prepare")}</button>
        <button type="button" className="btn" onClick={() => setOpen(false)}>{t("Cancel")}</button>
      </div>
    </form>
  );
}

type Targets = {
  workloads: { id: string; name: string; state: string; ports: { service: string; port: number; protocol: string; closed_paths?: ClosedPath[] }[] }[];
  guests: { id: string; name: string; kind: string; native_id: string; host: string; host_name: string; state: string; address: string | null }[];
  hosts: { id: string; name: string; address: string }[];
  nodes: { id: string; name: string }[];
};
export type PublishPreset = { kind: Kind; id: string };
// Ports of administration interfaces: open to everyone they need a sign-in or a knowing choice.
const ADMIN_PORTS = [22, 3389, 5900, 8006, 8443, 9090];

/** "Publish a port" on a guest's or host's page: the same form, with the target chosen. */
export function PublishPort({ preset }: { preset: PublishPreset }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const [open, setOpen] = useState(false);
  const { data: state } = useData<EntryState>("/api/public-entry");
  if (!canAct || !state || state.provider === "none") return null;
  return (
    <>
      <button className="btn" data-testid="publish-port" onClick={() => setOpen(true)}>{t("Publish a port")}</button>
      {open && <PublishDialog preset={preset} managed={state.provider === "managed"} onClose={() => setOpen(false)} start={flow.start} />}
      {flow.dialog}
    </>
  );
}

/** Publish any port of the fleet: an application, a virtual machine or container, a host or a private address. */
export function PublishDialog({ preset, managed, onClose, start }: { preset?: PublishPreset; managed: boolean; onClose: () => void; start: Start }) {
  const t = useT();
  const { data: targets } = useData<Targets>("/api/publications/targets");
  const { data: signInService } = useData<SignInGroups>("/api/publications/sign-in-groups", []);
  const defaultSignIn = !!signInService?.provider;
  const [kind, setKind] = useState<Kind>(preset?.kind ?? "workload");
  const [target, setTarget] = useState(preset?.id ?? "");
  const [service, setService] = useState("");
  const [address, setAddress] = useState("");
  const [via, setVia] = useState("");
  const [port, setPort] = useState("");
  const [protocol, setProtocol] = useState<Protocol>("http");
  const [publicPort, setPublicPort] = useState("");
  const [hostname, setHostname] = useState("");
  const [limited, setLimited] = useState(false);
  const [ranges, setRanges] = useState("");
  const [openChoice, setOpenChoice] = useState(false);
  const [adminChoice, setAdminChoice] = useState(false);
  const [https, setHttps] = useState(false);
  const [targetCheck, setTargetCheck] = useState<TargetCheck>({ check: "verify", authority: "" });
  const [internal, setInternal] = useState(false);
  const [signIn, setSignIn] = useState<SignInState | null>(null);
  const [rules, setRules] = useState<PathRule[]>([]);
  const [pathGroups, setPathGroups] = useState<string[]>([]);
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const layer4 = protocol !== "http";
  const guarded = !layer4 && (signIn ? signIn.mode === "required" : !limited && defaultSignIn);
  const name = hostname.trim().toLowerCase();
  const number = Number(port);
  const app = targets?.workloads.find((w) => w.id === target);
  const offered = app?.ports.filter((p) => (layer4 ? p.protocol === protocol : p.protocol === "tcp")) ?? [];
  const chosenPort = kind === "workload" ? offered.find((p) => `${p.service}:${p.port}` === service) ?? offered[0] : null;
  const targetPort = kind === "workload" ? chosenPort?.port ?? 0 : number;
  const admin = ADMIN_PORTS.includes(targetPort) && !limited && !guarded;
  const closed = chosenPort?.closed_paths ?? [];
  const pathRules = layer4 ? [] : withClosed(rules, closed);
  const body = () => ({
    kind, hostname: name, port: targetPort, protocol,
    ...(kind === "workload" ? { workload: target, service: chosenPort?.service } : {}),
    ...(kind === "guest" ? { guest: target } : {}),
    ...(kind === "host" ? { host: target } : {}),
    ...(kind === "address" ? { address: address.trim(), ...(via ? { via } : {}) } : {}),
    ...(layer4 ? { public_port: Number(publicPort) || targetPort, open_to_everyone: !limited && openChoice } : { certificate: internal ? "internal" : "acme", upstream_https: https, ...(https && managed ? { upstream_check: targetCheck.check, upstream_authority: targetCheck.check === "verify" ? targetCheck.authority : "" } : {}) }),
    access: limited ? ranges.split(/[\s,]+/).filter(Boolean) : [],
    admin_port_ok: admin && adminChoice,
    ...(!layer4 && signIn ? { sign_in: signIn } : {}),
    ...(pathRules.length ? { paths: pathRules, path_groups: asksSignIn(pathRules) ? pathGroups : [] } : {}),
  });
  async function check() {
    setError(null);
    try {
      // With the target once it is chosen: whether the entry reaches it is checked too.
      const { open_to_everyone: _open, admin_port_ok: _admin, sign_in: _sign, paths: _paths, path_groups: _groups, ...chosen } = body() as Record<string, unknown>;
      const named = targetPort > 0 && (kind === "address" ? address.trim() !== "" : target !== "");
      const asked = named ? { ...chosen, certificate: internal ? "internal" : "acme" } : { hostname: name, certificate: internal ? "internal" : "acme", protocol };
      setChecks((await api.post<{ checks: Check[] }>("/api/publications/preflight", asked)).checks);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  const choices = kind === "workload" ? targets?.workloads.map((w) => ({ id: w.id, label: w.name }))
    : kind === "guest" ? targets?.guests.map((g) => ({ id: g.id, label: `${g.name} (${g.kind === "vm" ? "VM" : t("container")} ${g.native_id}, ${g.host_name})${g.address ? ` · ${g.address}` : ` · ${t("no address known")}`}` }))
      : kind === "host" ? targets?.hosts.map((h) => ({ id: h.id, label: `${h.name} (${h.address})` })) : [];
  return (
    <Dialog open onClose={onClose} title={t("Publish")}>
      {!targets ? <Loading /> : (
        <form className="stack" data-testid="publish-form" onSubmit={(e) => { e.preventDefault(); onClose(); start(() => api.post<Job>("/api/publications", body())); }}>
          <label className="lbl">{t("What to publish")}
            <select className="field" name="publish-kind" value={kind} onChange={(e) => { setKind(e.target.value as Kind); setTarget(""); setService(""); }} disabled={!!preset}>
              <option value="workload">{t("An application")}</option>
              <option value="guest">{t("A virtual machine or container")}</option>
              <option value="host">{t("A host")}</option>
              <option value="address">{t("An address in your network")}</option>
            </select>
          </label>
          {kind !== "address" ? (
            <label className="lbl">{t("Target")}
              <select className="field" name="publish-target" value={target} onChange={(e) => { setTarget(e.target.value); setService(""); setRules([]); }} disabled={!!preset} required>
                <option value="" disabled>{t("Choose")}</option>
                {choices?.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
              </select>
            </label>
          ) : (
            <>
              <label className="lbl">{t("Private address")}
                <input className="field mono" name="publish-address" placeholder="192.168.1.60" value={address} onChange={(e) => setAddress(e.target.value)} required />
                <span className="help">{t("An address in 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 or 100.64.0.0/10.")}</span>
              </label>
              <label className="lbl">{t("Reached by")}
                <select className="field" name="publish-via" value={via} onChange={(e) => setVia(e.target.value)}>
                  <option value="">{t("The VPN hub")}</option>
                  {targets.nodes.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
                </select>
              </label>
            </>
          )}
          <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
            <legend className="lbl">{t("How")}</legend>
            <label className="chk"><input type="radio" name="publish-protocol" checked={protocol === "http"} onChange={() => setProtocol("http")} />{t("Web page over HTTPS, with a certificate")}</label>
            {managed && <label className="chk"><input type="radio" name="publish-protocol" checked={protocol === "tcp"} onChange={() => setProtocol("tcp")} />{t("TCP port, forwarded as it is")}</label>}
            {managed && <label className="chk"><input type="radio" name="publish-protocol" checked={protocol === "udp"} onChange={() => setProtocol("udp")} />{t("UDP port, forwarded as it is")}</label>}
            {layer4 && <span className="help">{t("A forwarded port has no certificate and nobody signs in in front of it: whoever may open it talks to the target directly.")}</span>}
          </fieldset>
          {kind === "workload" ? (
            offered.length > 0 ? (
              <label className="lbl">{t("Port")}
                <select className="field" name="publish-port" value={chosenPort ? `${chosenPort.service}:${chosenPort.port}` : ""} onChange={(e) => setService(e.target.value)}>
                  {offered.map((p) => <option key={`${p.service}:${p.port}`} value={`${p.service}:${p.port}`}>{p.service}:{p.port}</option>)}
                </select>
              </label>
            ) : target ? <p className="small muted">{t("This application offers no such port outside.")}</p> : null
          ) : (
            <label className="lbl">{t("Port at the target")}
              <input className="field mono" type="number" min={1} max={65535} name="publish-target-port" value={port} onChange={(e) => setPort(e.target.value)} required />
            </label>
          )}
          {layer4 && (
            <label className="lbl">{t("Public port of the entry")}
              <input className="field mono" type="number" min={1} max={65535} name="publish-public-port" placeholder={targetPort ? String(targetPort) : ""} value={publicPort} onChange={(e) => setPublicPort(e.target.value)} />
              <span className="help">{t("Empty: the same number as at the target. Ports 22, 80, 443, 8443 and the VPN's port are taken.")}</span>
            </label>
          )}
          <label className="lbl">{t("Host name")}
            <input className="field mono" name="publish-hostname" placeholder="media.example.org" value={hostname} onChange={(e) => { setHostname(e.target.value); setChecks(null); }} required />
            <span className="help">{layer4 ? t("The name people use; its DNS record should point to the entry.") : t("A name of your own domain. Its DNS record must point to the entry before you publish.")}</span>
          </label>
          <fieldset className="stack" style={{ border: "none", padding: 0, margin: 0 }}>
            <legend className="lbl">{t("Who may open it?")}</legend>
            <label className="chk"><input type="radio" name="publish-access" checked={!limited} onChange={() => setLimited(false)} />{t("Everyone who knows the name")}</label>
            <label className="chk"><input type="radio" name="publish-access" checked={limited} onChange={() => setLimited(true)} />{t("Only these address ranges")}</label>
            {limited && <input className="field mono" name="publish-ranges" placeholder="198.51.100.0/24, 10.213.0.0/24" value={ranges} onChange={(e) => setRanges(e.target.value)} required />}
            {layer4 && !limited && <label className="chk"><input type="checkbox" name="publish-open" checked={openChoice} onChange={(e) => setOpenChoice(e.target.checked)} required />{t("Yes, this port is open to everyone on the internet.")}</label>}
            {admin && <label className="chk"><input type="checkbox" name="publish-admin" checked={adminChoice} onChange={(e) => setAdminChoice(e.target.checked)} required />{t("Port {port} administers a machine. Yes, publish it to everyone without a sign-in in front.", { port: targetPort })}</label>}
          </fieldset>
          {!layer4 && <SignInDefault limited={limited} value={signIn} onChange={setSignIn} name="publish-sign-in" />}
          {!layer4 && <PathsChoice rules={pathRules} onRules={setRules} groups={pathGroups} onGroups={setPathGroups} closed={closed} askable={managed && !guarded} name="publish-paths" />}
          {!layer4 && (
            <>
              <label className="chk"><input type="checkbox" name="publish-https" checked={https} onChange={(e) => setHttps(e.target.checked)} />{t("The target answers over HTTPS itself (such as Proxmox on port 8006)")}</label>
              {https && managed && <TargetCheckChoice value={targetCheck} onChange={setTargetCheck} name="publish-target" />}
              <label className="chk"><input type="checkbox" name="publish-internal" checked={internal} onChange={(e) => { setInternal(e.target.checked); setChecks(null); }} />{t("Certificate from Caddy's own authority (for names that are not public)")}</label>
            </>
          )}
          {checks && (
            <div className="stack small" data-testid="publish-preflight">
              {checks.map((c) => (
                <div key={c.id}>
                  <div className="row between"><span>{c.text}</span><Pill state={c.ok ? "ok" : c.blocking ? "failed" : "warning"}>{c.ok ? t("passed") : c.blocking ? t("failed") : t("check")}</Pill></div>
                  {!c.ok && c.todo && <span className="muted">{c.todo}</span>}
                </div>
              ))}
            </div>
          )}
          {error && <div className="banner warn small">{error}</div>}
          <div className="row">
            <button type="button" className="btn" onClick={check} disabled={!name}>{t("Check the name")}</button>
            <button className="btn primary" disabled={!name || !targetPort || (kind !== "address" && !target)}>{t("Prepare")}</button>
            <button type="button" className="btn" onClick={onClose}>{t("Cancel")}</button>
          </div>
        </form>
      )}
    </Dialog>
  );
}
