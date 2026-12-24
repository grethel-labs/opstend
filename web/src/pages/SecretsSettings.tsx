import { useEffect, useState, type ReactNode } from "react";
import { api, type Host, type Job } from "../api";
import { Loading, useJobFlow } from "../components/ui";
import { Button, Choice, Field, Link, List, Section, Setting, State as Pill, Switch, Table, Text, type ActionResult, type Column } from "../elements";
import { useCan, useData, useLang, useT, useTn } from "../lib";
import { useSettings } from "./settings/draft";
import { AppsOverview } from "../config/AppsOverview";
import { TaskSteps, useTask, type Task } from "./AddHost";

type Status = { initialized: boolean; sealed: boolean; progress: number; threshold: number; shares: number; version: string };
type State = {
  provider: "builtin" | "managed" | "external";
  address: string;
  host: string;
  unseal: "auto" | "manual" | "external";
  shares: number;
  threshold: number;
  active: boolean;
  has_credentials: boolean;
  secrets: { total: number; in_openbao: number; built_in: number };
  access_data: { purpose: string; title: string; count: number }[];
  shares_to_show: boolean;
  status: Status | null;
  problem: string;
  not_ready: string;
  setting_up: boolean;
  waiting: string[];
};

/** Runs a changing call and says why, when it did not work. */
function useCall() {
  const [problem, setProblem] = useState("");
  async function call(work: () => Promise<unknown>): Promise<ActionResult> {
    setProblem("");
    try {
      await work();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setProblem(reason);
      return { ok: false, reason };
    }
  }
  return { problem, setProblem, call };
}

/** A sentence in the index, as a note or, without `tone`, as plain text. */
function Note({ id, name, text, tone, quiet }: { id: string; name: string; text: string; tone?: "ok" | "warn" | "info"; quiet?: boolean }) {
  return (
    <Text id={id} name={name} value={text} quiet={quiet}>
      {tone ? <div className={tone === "info" ? "banner small" : `banner ${tone} small`} role={tone === "warn" ? "alert" : undefined}>{text}</div> : <span className="small">{text}</span>}
    </Text>
  );
}

/** What is seen is short; what is read out says which one it is. */
const Which = ({ short, full }: { short: string; full: string }) => <><span aria-hidden="true">{short}</span><span className="sr-only">{full}</span></>;

const words = (text: string) => text.split(/\s+/).filter(Boolean);

/** OpenBao holds the secrets of applications and services; OpsTend keeps only its own access data. */
export function SecretsSettings() {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const { data, error, reload } = useData<State>(isAdmin ? "/api/secrets" : null, []);
  const flow = useJobFlow();
  const kept = t("Where secrets are kept");
  if (!isAdmin) return <Section id="secrets" name={kept}><Text id="secrets/only-administrators" name={kept} quiet>{t("Only administrators can change where secrets are kept.")}</Text></Section>;
  if (error) return <Note id="secrets/not-loaded" name={t("Problem")} text={error} tone="warn" />;
  if (!data) return <Loading />;
  const updated = data.provider === "builtin";
  const where = updated
    ? t("Still in the built-in store, until they move into OpenBao")
    : data.provider === "managed"
      ? (data.host ? t("OpenBao, run by OpsTend on {host}", { host: data.host }) : t("OpenBao, run by OpsTend"))
      : t("Your own OpenBao or Vault");
  const left = data.active && data.secrets.built_in > 0;
  const counted = tn("{n} secret of applications and services: {inside} in OpenBao, {builtin} still in the built-in store.", "{n} secrets of applications and services: {inside} in OpenBao, {builtin} still in the built-in store.", data.secrets.total, { n: data.secrets.total, inside: data.secrets.in_openbao, builtin: data.secrets.built_in });
  const sealed = data.status && (data.status.sealed ? t("OpenBao is sealed.") : t("OpenBao is open."));

  return (
    <div className="settings-secrets">
      <Section id="secrets/where" name={kept} state={data.status?.sealed || data.problem ? "warning" : undefined}
        sub={t("OpenBao holds the secrets of applications and services. OpsTend keeps only its own access data built in: what it needs to sign people in, reach and change hosts, notify, restore backups, and open or restore OpenBao.")}>
        <div className="stack" data-testid="secrets-where">
          <Text id="secrets/where/kept" name={kept} value={[where, data.address].filter(Boolean).join(" · ")}>
            <div className="row between"><b>{where}</b>{data.address && <span className="mono small">{data.address}</span>}</div>
          </Text>
          <Note id="secrets/where/count" name={kept} text={counted} quiet />
          {data.setting_up && <Note id="secrets/where/setting-up" name={kept} text={t("OpsTend is setting OpenBao up; its job shows how far it is.")} tone="info" />}
          {!data.setting_up && data.not_ready && <Note id="secrets/where/not-ready" name={t("Problem")} text={data.not_ready} tone="warn" />}
          {data.problem && <Note id="secrets/where/problem" name={t("Problem")} text={data.problem} tone="warn" />}
          {sealed && <Note id="secrets/where/state" name="OpenBao" text={[sealed, data.status!.version].filter(Boolean).join(" ")} />}
          {(left || (!data.active && data.address && data.has_credentials && !data.setting_up)) && (
            <div><Button id="secrets/move" name={t("Move them into OpenBao")} look="primary" effect="change" call="POST /api/secrets/move"
              onPress={() => flow.start(() => api.post<Job>("/api/secrets/move", { to: "openbao" }))} /></div>
          )}
        </div>
      </Section>
      {data.status?.sealed && <Unseal state={data} onDone={reload} />}
      {data.shares_to_show && <ShowShares onDone={reload} />}
      <UnsealMode state={data} onDone={reload} />
      <AppsOverview />
      {data.active && <NodeAccess />}
      {data.active && <AppAccess />}
      {!data.active && !data.setting_up && <><RunOpenBao start={flow.start} updated={updated} /><ExternalOpenBao onDone={reload} /></>}
      <AccessData items={data.access_data} />
      {flow.dialog}
    </div>
  );
}

/** What stays built in, and why: the rule, with counts, never a value. */
function AccessData({ items }: { items: State["access_data"] }) {
  const t = useT();
  const name = t("OpsTend's own access data");
  return (
    <Section id="secrets/own" name={name} sub={t("Kept built in, encrypted with the cluster's key, so that OpsTend can still work and repair OpenBao while OpenBao is down. Repairing or restoring OpenBao never needs OpenBao.")}>
      <List id="secrets/own/list" name={name} items={items} idOf={(i) => i.purpose} nameOf={(i) => i.title} empty={t("None yet.")} data-testid="access-data">
        {(i) => <span className="small">{t("{title}: {count}", { title: i.title, count: i.count })}</span>}
      </List>
    </Section>
  );
}

function RunOpenBao({ start, updated }: { start: (create: () => Promise<Job>) => Promise<ActionResult>; updated: boolean }) {
  const t = useT();
  const { data: hosts } = useData<Host[]>("/api/hosts", []);
  const [host, setHost] = useState("");
  const [unseal, setUnseal] = useState<"auto" | "manual">("auto");
  const [shares, setShares] = useState("3");
  const [threshold, setThreshold] = useState("2");
  const usable = (hosts ?? []).filter((h) => h.platform === "linux");
  const prepare = () => start(() => api.post<Job>("/api/secrets/openbao", { host: host || null, unseal, shares: unseal === "auto" ? 1 : Number(shares), threshold: unseal === "auto" ? 1 : Number(threshold) }));
  return (
    <Section id="secrets/run" name={t("Run OpenBao")} sub={updated
      ? t("OpsTend runs OpenBao as a system service, sealed and backed up like any application, and moves the secrets into it: one job you approve. Each secret is read back before it leaves the built-in store.")
      : t("OpsTend runs OpenBao as a system service, sealed and backed up like any application. It picks a host by itself unless you choose one.")}>
      <form className="settings-rows settings-asked" onSubmit={(e) => { e.preventDefault(); void prepare(); }}>
        <Choice id="secrets/run/host" name={t("Host")} field="openbao-host" value={host} onChange={setHost}
          options={[{ value: "", name: t("Chosen by OpsTend") }, ...usable.map((h) => ({ value: h.id, name: h.name }))]} />
        <Choice id="secrets/run/unseal" name={t("After a restart, OpenBao is sealed. Who unseals it?")} look="list" field="openbao-unseal" value={unseal} onChange={(v) => setUnseal(v as "auto" | "manual")}
          options={[
            { value: "auto", name: t("OpsTend, by itself"), help: t("Convenient. Whoever takes over a controller of OpsTend can then open OpenBao too.") },
            { value: "manual", name: t("A person"), help: t("Safer. You get the unseal keys once to keep them; after a restart your phone hears about it, and you paste the keys on one page. OpsTend only passes them on.") },
          ]} />
        {unseal === "manual" && <>
          <Field id="secrets/run/shares" name={t("Key shares")} type="number" min={1} max={10} field="openbao-shares" value={shares} onChange={setShares} />
          <Field id="secrets/run/threshold" name={t("Needed to unseal")} type="number" min={1} max={Number(shares)} field="openbao-threshold" value={threshold} onChange={setThreshold} />
        </>}
        <div className="row">
          <Button id="secrets/run/prepare" name={t("Prepare")} look="primary" effect="change" call="POST /api/secrets/openbao" submit disabled={!usable.length && t("No Linux host yet.")} onPress={prepare} />
        </div>
      </form>
      {!usable.length && <Note id="secrets/run/no-host" name={t("Run OpenBao")} text={t("No Linux host yet.")} quiet />}
    </Section>
  );
}

function ExternalOpenBao({ onDone }: { onDone: () => void }) {
  const t = useT();
  const [form, setForm] = useState({ address: "", ca_pem: "", role_id: "", secret_id: "" });
  const [saved, setSaved] = useState("");
  const { problem, call } = useCall();
  const set = (k: keyof typeof form) => (v: string) => setForm((f) => ({ ...f, [k]: v }));
  const name = t("Use your own OpenBao or Vault");
  const save = () => {
    setSaved("");
    return call(async () => {
      await api.put("/api/secrets/external", form);
      setSaved(t("OpenBao works. Secrets already stored move into it in a job for you to approve."));
      onDone();
    });
  };
  return (
    <Section id="secrets/external" name={name} sub={t("Instead of one OpsTend runs; then nothing is installed. OpsTend needs an AppRole that may create, read and delete under the KV version 2 mount \"opstend\". It is tried before it is saved.")}>
      <form className="settings-rows settings-asked" onSubmit={(e) => { e.preventDefault(); void save(); }}>
        <Field id="secrets/external/address" name={t("Address")} field="external-address" placeholder="https://bao.example.org:8200" value={form.address} onChange={set("address")} />
        <Field id="secrets/external/ca" name={t("Certificate authority (PEM, if not a public one)")} lines={3} mono field="external-ca" value={form.ca_pem} onChange={set("ca_pem")} />
        <Field id="secrets/external/role" name="Role ID" mono autoComplete="off" field="external-role" value={form.role_id} onChange={set("role_id")} />
        <Field id="secrets/external/secret" name="Secret ID" mono type="password" autoComplete="off" field="external-secret" value={form.secret_id} onChange={set("secret_id")} />
        <div className="row"><Button id="secrets/external/save" name={t("Try and save")} effect="change" by="person" call="PUT /api/secrets/external" submit onPress={save} /></div>
      </form>
      {problem && <Note id="secrets/external/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
      {saved && <Note id="secrets/external/saved" name={name} text={saved} tone="ok" />}
    </Section>
  );
}

function Unseal({ state, onDone }: { state: State; onDone: () => void }) {
  const t = useT();
  const tn = useTn();
  const [share, setShare] = useState("");
  const [status, setStatus] = useState<Status | null>(state.status);
  const { problem, call } = useCall();
  const give = (body: { share?: string; reset?: boolean }) => call(async () => {
    const next = await api.post<Status>("/api/secrets/unseal", body);
    setStatus(next);
    setShare("");
    if (!next.sealed) onDone();
  });
  const name = t("Unseal OpenBao");
  const threshold = status?.threshold ?? state.threshold;
  const given = tn("{progress} of {threshold} key given", "{progress} of {threshold} keys given", threshold, { progress: status?.progress ?? 0, threshold });
  return (
    <Section id="secrets/unseal" name={name} state="warning" sub={t("OpsTend passes each key on to OpenBao and keeps nothing of it.")}>
      <form className="settings-rows settings-asked" data-testid="unseal" onSubmit={(e) => { e.preventDefault(); void give({ share }); }}>
        {state.waiting.length > 0 && <Note id="secrets/unseal/waiting" name={name} text={t("Waiting: {names}", { names: state.waiting.join(", ") })} />}
        <Text id="secrets/unseal/progress" name={name} value={given}><b className="small">{given}</b></Text>
        <Field id="secrets/unseal/key" name={t("Unseal key")} mono type="password" autoComplete="off" field="unseal-share" value={share} onChange={setShare} />
        <div className="row">
          <Button id="secrets/unseal/give" name={t("Give this key")} look="primary" effect="change" by="person" call="POST /api/secrets/unseal" submit disabled={!share.trim() && t("Paste an unseal key first.")} onPress={() => give({ share })} />
          <Button id="secrets/unseal/reset" name={t("Start over")} effect="change" by="person" call="POST /api/secrets/unseal" onPress={() => give({ reset: true })} />
        </div>
      </form>
      {problem && <Note id="secrets/unseal/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
    </Section>
  );
}

function ShowShares({ onDone }: { onDone: () => void }) {
  const t = useT();
  const [shares, setShares] = useState<string[] | null>(null);
  const { problem, call } = useCall();
  return (
    <Section id="secrets/keys" name={t("Your unseal keys")} sub={t("Shown once. Keep them apart - for example with different people or in different password managers. Without enough of them, OpenBao cannot be opened again after a restart.")}>
      {shares ? (
        <div className="stack">
          <ol className="mono small" data-testid="unseal-shares" data-zorec-private="">{shares.map((s) => <li key={s}>{s}</li>)}</ol>
          <div><Button id="secrets/keys/kept" name={t("I have kept them")} effect="look" onPress={onDone} /></div>
        </div>
      ) : (
        <div><Button id="secrets/keys/show" name={t("Show the unseal keys once")} look="primary" effect="change" by="person" call="POST /api/secrets/shares"
          onPress={() => call(async () => setShares((await api.post<{ shares: string[] }>("/api/secrets/shares", {})).shares))} /></div>
      )}
      {problem && <Note id="secrets/keys/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
    </Section>
  );
}

function UnsealMode({ state, onDone }: { state: State; onDone: () => void }) {
  const t = useT();
  const tn = useTn();
  const { entries } = useSettings();
  const [keys, setKeys] = useState("");
  const { problem, call } = useCall();
  const change = (unseal: "auto" | "manual") => call(async () => {
    await api.put("/api/secrets/unseal-mode", { unseal, shares: words(keys) });
    setKeys("");
    onDone();
  });
  const name = t("Unsealing after a restart");
  const ours = state.provider === "managed";
  const who = !ours ? t("Not run by OpsTend") : state.unseal === "auto" ? t("OpsTend unseals OpenBao by itself.") : t("A person unseals OpenBao; your phone hears about it.");
  const changes = ours && state.active;
  return (
    <Section id="secrets/mode" name={name}>
      <div className="stack">
        <Setting id="secrets/unsealing" name={entries?.get("secrets/unsealing")?.name ?? name} type="read" value={who}>
          {!changes ? null : state.unseal === "auto"
            ? <Button id="secrets/unsealing/person" name={t("Let a person unseal it")} effect="change" by="person" call="PUT /api/secrets/unseal-mode" onPress={() => change("manual")} />
            : <Button id="secrets/unsealing/auto" name={t("Let OpsTend unseal it")} effect="change" by="person" call="PUT /api/secrets/unseal-mode" disabled={!keys.trim() && t("Paste an unseal key first.")} onPress={() => change("auto")} />}
        </Setting>
        {changes && state.unseal !== "auto" && <Field id="secrets/mode/keys" name={tn("To let OpsTend do it again, give {count} unseal key", "To let OpsTend do it again, give {count} unseal keys", state.threshold)}
          type="password" lines={2} mono field="mode-shares" value={keys} onChange={setKeys} />}
        {problem && <Note id="secrets/mode/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
      </div>
    </Section>
  );
}

type GrantDoc = { node: string; area: string; access: "read" | "write"; reason: string; by: string; at: number; closed?: boolean };
type NodeDoc = { node: string; name: string; external: boolean; applications: string[]; grants: GrantDoc[] };
type Access = { nodes: NodeDoc[]; state: { ready?: boolean; problem?: string } };

/** What each node may read in OpenBao: its applications' secrets by itself, more only if a person grants it. */
function NodeAccess() {
  const t = useT();
  const { data, reload, error } = useData<Access>("/api/secrets/access", []);
  const [form, setForm] = useState({ node: "", area: "", access: "read" as "read" | "write", reason: "" });
  const [taken, setTaken] = useState("");
  const { problem, call } = useCall();
  if (error) return <Note id="secrets/access/not-loaded" name={t("Problem")} text={error} tone="warn" />;
  if (!data) return <Loading />;
  const node = form.node || data.nodes[0]?.node || "";
  const chosen = data.nodes.find((n) => n.node === node);
  const grant = () => {
    setTaken("");
    return call(async () => {
      await api.post("/api/secrets/grants", { ...form, node });
      setForm((f) => ({ ...f, area: "", reason: "" }));
      reload();
    });
  };
  const revoke = (g: GrantDoc) => {
    setTaken("");
    return call(async () => {
      await api.post("/api/secrets/grants/remove", { node: g.node, area: g.area });
      setTaken(t("Taken away. What the node read before may still be on it - change those secrets if that matters."));
      reload();
    });
  };
  const name = t("Access per node");
  const columns: Column<NodeDoc>[] = [
    { key: "node", name: t("Node"), cell: (n) => <><b>{n.name}</b>{n.external && <> <Pill tone="warn">{t("other site")}</Pill></>}</> },
    { key: "own", name: t("By itself"), cell: (n) => <span className="small">{n.applications.length ? n.applications.join(", ") : "–"}</span> },
    { key: "granted", name: t("Granted"), cell: (n) => (n.grants.length ? n.grants.map((g) => (
      <div key={g.area} className="row small">
        <span className="mono">{g.area}</span> <span className="muted">{g.access === "write" ? t("read and change") : t("read")}</span>
        {g.closed && <Pill tone="warn">{t("no longer given")} - {t("Only OpsTend reads the secrets of services and subscriptions. No node is given them, so this grant no longer counts. Take it away when you like.")}</Pill>}
        <Button id={`secrets/access/nodes/${n.node}/take/${encodeURIComponent(g.area)}`} name={t("Take {area} away from {node}", { area: g.area, node: n.name })} small effect="change" by="person" call="POST /api/secrets/grants/remove" onPress={() => revoke(g)}>
          <Which short={t("Take away")} full={t("Take {area} away from {node}", { area: g.area, node: n.name })} />
        </Button>
      </div>
    )) : "–") },
  ];
  const access = [{ value: "read", name: t("read") }, { value: "write", name: t("read and change") }];
  return (
    <Section id="secrets/access" name={name} flush sub={t("Each node signs in to OpenBao with its own certificate and reads the secrets of the applications on its machine itself; that moves with them. Anything more, a person grants here. OpenBao writes down every use.")}>
      {data.state.problem && <Note id="secrets/access/problem" name={t("Problem")} tone="warn" text={t("OpenBao does not let OpsTend set up the access of nodes: {reason}. Until then the leading node passes secrets on.", { reason: data.state.problem })} />}
      <Table id="secrets/access/nodes" name={name} items={data.nodes} idOf={(n) => n.node} nameOf={(n) => n.name} columns={columns} />
      <form className="settings-rows settings-asked body" onSubmit={(e) => { e.preventDefault(); void grant(); }}>
        <Choice id="secrets/access/node" name={t("Node")} field="grant-node" value={node} onChange={(v) => setForm({ ...form, node: v })} options={data.nodes.map((n) => ({ value: n.node, name: n.name }))} />
        <Field id="secrets/access/area" name={t("Area")} mono field="grant-area" placeholder="shared/backup/" value={form.area} onChange={(v) => setForm((f) => ({ ...f, area: v }))} />
        <Choice id="secrets/access/may" name={t("May")} field="grant-access" value={form.access} onChange={(v) => setForm({ ...form, access: v as "read" | "write" })} options={access} />
        <Field id="secrets/access/reason" name={t("Why")} field="grant-reason" value={form.reason} onChange={(v) => setForm((f) => ({ ...f, reason: v }))} />
        {chosen?.external && <Note id="secrets/access/other-site" name={name} tone="warn" text={t("This node is at another site. Whoever takes it over can read what you grant it.")} />}
        <div className="row"><Button id="secrets/access/grant" name={t("Grant")} effect="change" by="person" call="POST /api/secrets/grants" submit disabled={!form.area.trim() && t("Say which area to grant.")} onPress={grant} /></div>
      </form>
      {problem && <Note id="secrets/access/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
      {taken && <Note id="secrets/access/taken" name={name} text={taken} tone="ok" />}
    </Section>
  );
}

type Rights = { state: "ok" | "missing" | "update" | "unknown" | "none"; provider: State["provider"]; unseal: State["unseal"]; threshold: number; lines: string; problem: string; workload: string };
type AccessDoc = { name: string; prefixes: string[]; secret_id_days: number; secret_id_uses: number; cidrs: string[]; by: string; renewed_at: number; expires_at: number | null; present: boolean | null; expiring: boolean };
type Apps = { rights: Rights; accesses: AccessDoc[] };
type Issued = { access: AccessDoc; role_id: string; secret_id: string };
type ValueDoc = { path: string; fields: string[]; by: string | null; known: boolean };

/** Applications outside OpsTend read their secrets from OpenBao with an AppRole of their own: read only, below apps/<name>/. */
function AppAccess() {
  const t = useT();
  const { data, reload, error } = useData<Apps>("/api/secrets/apps", []);
  const [issued, setIssued] = useState<Issued | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [removed, setRemoved] = useState("");
  const { problem, call } = useCall();
  if (error) return <Note id="secrets/apps/not-loaded" name={t("Problem")} text={error} tone="warn" />;
  if (!data) return <Loading />;
  const renew = (a: AccessDoc) => {
    setRemoved("");
    return call(async () => {
      setIssued(await api.post<Issued>(`/api/secrets/apps/${encodeURIComponent(a.name)}/secret-id`, { keep_old: false }));
      reload();
    });
  };
  const remove = (a: AccessDoc) => {
    setRemoved("");
    return call(async () => {
      await api.del(`/api/secrets/apps/${encodeURIComponent(a.name)}`);
      setRemoved(t("Removed. Its values stay in OpenBao until you remove them."));
      reload();
    });
  };
  const name = t("Access for applications outside OpsTend");
  const row = (a: AccessDoc) => `secrets/apps/list/${encodeURIComponent(a.name)}`;
  const columns: Column<AccessDoc>[] = [
    { key: "name", name: t("Name"), cell: (a) => <><b className="mono">{a.name}</b>{a.present === false && <> <Pill tone="warn">{t("missing in OpenBao")}</Pill></>}</> },
    { key: "reads", name: t("Reads"), cell: (a) => <span className="small mono">{a.prefixes.join(", ")}</span> },
    { key: "secret", name: t("Secret ID"), cell: (a) => <Expiry access={a} /> },
    { key: "do", name: t("Actions"), cell: (a) => (
      <div className="row">
        <Button id={`${row(a)}/values`} name={t("Values")} small effect="look" pressed={open === a.name} onPress={() => setOpen(open === a.name ? null : a.name)} />
        <Button id={`${row(a)}/renew`} name={t("New secret ID for {name}", { name: a.name })} small effect="change" by="person" call="POST /api/secrets/apps/{}/secret-id" onPress={() => renew(a)}>
          <Which short={t("New secret ID")} full={t("New secret ID for {name}", { name: a.name })} />
        </Button>
        <Button id={`${row(a)}/remove`} name={t("Remove the access {name}", { name: a.name })} look="danger" small effect="change" by="person" call="DELETE /api/secrets/apps/{}" onPress={() => remove(a)}>
          <Which short={t("Remove")} full={t("Remove the access {name}", { name: a.name })} />
        </Button>
      </div>
    ) },
  ];
  return (
    <Section id="secrets/apps" name={name} sub={t("An application that runs elsewhere - a service on a Proxmox host, say - reads its secrets from OpenBao with an AppRole of its own. It may only read below apps/<name>/, never write. OpenBao writes down every use.")}>
      <div className="stack" data-testid="app-access">
        {data.rights.state === "missing" && <MoreRights rights={data.rights} onDone={reload} />}
        {data.rights.state === "update" && <UpdateFirst rights={data.rights} />}
        {data.rights.state === "unknown" && <Note id="secrets/apps/unknown" name={t("Problem")} tone="warn" text={t("OpsTend cannot tell whether it may manage these accesses: {reason}", { reason: data.rights.problem })} />}
        {issued && <ShowIssued issued={issued} onDone={() => setIssued(null)} />}
        {data.accesses.length > 0 && <Table id="secrets/apps/list" name={name} items={data.accesses} idOf={(a) => encodeURIComponent(a.name)} nameOf={(a) => a.name} columns={columns} />}
        {problem && <Note id="secrets/apps/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
        {removed && <Note id="secrets/apps/removed" name={name} text={removed} tone="info" />}
        {open && <AppValues name={open} />}
        {data.rights.state === "ok" && <NewAccess onIssued={(i) => { setIssued(i); reload(); }} />}
      </div>
    </Section>
  );
}

function Expiry({ access }: { access: AccessDoc }) {
  const t = useT();
  const lang = useLang();
  if (!access.expires_at) return <span className="muted small">{t("does not expire")}</span>;
  const date = new Date(access.expires_at * 1000).toLocaleDateString(lang, { dateStyle: "medium" });
  return access.expiring
    ? <Pill tone="warn">{t("expires {date} - give a new one", { date })}</Pill>
    : <span className="small">{t("until {date}", { date })}</span>;
}

const select = (e: { currentTarget: { select: () => void } }) => e.currentTarget.select();

/** Role ID and secret ID, shown once: OpsTend keeps neither. */
function ShowIssued({ issued, onDone }: { issued: Issued; onDone: () => void }) {
  const t = useT();
  const give = t("Give these to {name} now. They are shown once; OpsTend keeps neither.", { name: issued.access.name });
  return (
    <div className="banner stack" data-testid="app-access-issued" data-zorec-private="">
      <b>{give}</b>
      <Field id="secrets/apps/issued/role" name="Role ID" mono secret readOnly field="issued-role-id" value={issued.role_id} onChange={() => undefined} onFocus={select} />
      <Field id="secrets/apps/issued/secret" name="Secret ID" mono secret readOnly field="issued-secret-id" value={issued.secret_id} onChange={() => undefined} onFocus={select} />
      <div><Button id="secrets/apps/issued/kept" name={t("I have kept them")} effect="look" onPress={onDone} /></div>
    </div>
  );
}

function NewAccess({ onIssued }: { onIssued: (i: Issued) => void }) {
  const t = useT();
  const [form, setForm] = useState({ name: "", prefixes: "", days: "365", uses: "0", cidrs: "" });
  const { problem, call } = useCall();
  const set = (k: keyof typeof form) => (v: string) => setForm((f) => ({ ...f, [k]: v }));
  const lines = (text: string) => text.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
  const make = () => call(async () => {
    onIssued(await api.post<Issued>("/api/secrets/apps", { name: form.name.trim(), prefixes: lines(form.prefixes), secret_id_days: Number(form.days), secret_id_uses: Number(form.uses), cidrs: lines(form.cidrs) }));
    setForm((f) => ({ ...f, name: "", prefixes: "", cidrs: "" }));
  });
  const name = form.name.trim() || "<name>";
  return (
    <form className="settings-rows settings-asked" onSubmit={(e) => { e.preventDefault(); void make(); }}>
      <Field id="secrets/apps/new/name" name={t("Name of the application")} mono field="access-name" placeholder="workstation" maxLength={40} value={form.name} onChange={set("name")} />
      <Field id="secrets/apps/new/prefixes" name={t("May read (empty: all of apps/{name}/)", { name })} mono field="access-prefixes" placeholder={`apps/${name}/`} value={form.prefixes} onChange={set("prefixes")} />
      <details>
        <summary className="small">{t("Secret ID and networks")}</summary>
        <div className="settings-rows settings-asked">
          <Field id="secrets/apps/new/days" name={t("Secret ID valid for days (0: no expiry)")} type="number" min={0} max={3650} field="access-days" value={form.days} onChange={set("days")} />
          <Field id="secrets/apps/new/uses" name={t("Sign-ins per secret ID (0: no limit)")} type="number" min={0} field="access-uses" value={form.uses} onChange={set("uses")} />
          <Field id="secrets/apps/new/networks" name={t("Only from these networks (CIDR, empty: any)")} mono field="access-cidrs" placeholder="10.20.10.0/24" value={form.cidrs} onChange={set("cidrs")} />
        </div>
        <Note id="secrets/apps/new/lifetime" name={t("Secret ID and networks")} quiet text={t("Tokens last 15 minutes, at most one hour. A secret ID that expires needs a new one in time; the page warns 30 days before.")} />
      </details>
      {problem && <Note id="secrets/apps/new/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
      <div className="row"><Button id="secrets/apps/new/create" name={t("Create access")} look="primary" effect="change" by="person" call="POST /api/secrets/apps" submit disabled={!form.name.trim() && t("Give it a name.")} onPress={make} /></div>
    </form>
  );
}

function AppValues({ name }: { name: string }) {
  const t = useT();
  const { data, reload, error } = useData<ValueDoc[]>(`/api/secrets/apps/${encodeURIComponent(name)}/values`, []);
  const [form, setForm] = useState({ path: "", field: "password", value: "", generate: true });
  const [shown, setShown] = useState<{ path: string; field: string; value: string } | null>(null);
  const { problem, call } = useCall();
  const at = `/api/secrets/apps/${encodeURIComponent(name)}/values`;
  const store = () => call(async () => {
    const made = await api.post<{ path: string; field: string; value: string | null }>(at, form.generate ? { path: form.path.trim(), field: form.field.trim(), generate: true } : { path: form.path.trim(), field: form.field.trim(), value: form.value });
    setShown(made.value ? { path: made.path, field: made.field, value: made.value } : null);
    setForm((f) => ({ ...f, path: "", value: "" }));
    reload();
  });
  const reveal = (path: string, field: string) => call(async () => setShown(await api.post<{ path: string; field: string; value: string }>(`${at}/reveal`, { path, field })));
  const remove = (path: string) => call(async () => {
    await api.post(`${at}/remove`, { path });
    setShown(null);
    reload();
  });
  const title = t("Values of {name}", { name });
  const row = (path: string) => `secrets/values/list/${encodeURIComponent(path)}`;
  const columns: Column<ValueDoc>[] = [
    { key: "path", name: t("Path"), cell: (v) => <span className="mono small">{v.path}</span> },
    { key: "fields", name: t("Fields"), cell: (v) => (v.fields.length ? <div className="row">{v.fields.map((f) => (
      <Button key={f} id={`${row(v.path)}/reveal/${encodeURIComponent(f)}`} name={t("Reveal {field} of {path}", { field: f, path: v.path })} small effect="change" by="person" call="POST /api/secrets/apps/{}/values/reveal" onPress={() => reveal(v.path, f)}>
        <Which short={t("Reveal {field}", { field: f })} full={t("Reveal {field} of {path}", { field: f, path: v.path })} />
      </Button>
    ))}</div> : <span className="muted small">{t("made elsewhere")}</span>) },
    { key: "do", name: t("Actions"), cell: (v) => (
      <Button id={`${row(v.path)}/remove`} name={t("Remove {path}", { path: v.path })} look="danger" small effect="change" by="person" call="POST /api/secrets/apps/{}/values/remove" onPress={() => remove(v.path)}>
        <Which short={t("Remove")} full={t("Remove {path}", { path: v.path })} />
      </Button>
    ) },
  ];
  return (
    <div className="stack" data-testid="app-values">
      <b>{title}</b>
      <Note id="secrets/values/about" name={title} quiet text={t("Listed by path and field, never by value. Revealing one is recorded.")} />
      {shown && (
        <div className="banner small stack" data-testid="app-value-shown" data-zorec-private="">
          <Field id="secrets/values/shown" name={t("{path}, field {field}:", { path: `apps/${name}/${shown.path}`, field: shown.field })} mono secret readOnly field="shown-value" value={shown.value} onChange={() => undefined} onFocus={select} />
          <div><Button id="secrets/values/hide" name={t("Hide")} small effect="look" onPress={() => setShown(null)} /></div>
        </div>
      )}
      {error ? <Note id="secrets/values/not-loaded" name={t("Problem")} text={error} tone="warn" />
        : data ? <Table id="secrets/values/list" name={title} items={data} idOf={(v) => encodeURIComponent(v.path)} nameOf={(v) => v.path} columns={columns} empty={t("None yet.")} /> : <Loading />}
      <form className="settings-rows settings-asked" onSubmit={(e) => { e.preventDefault(); void store(); }}>
        <Field id="secrets/values/path" name={t("Path below apps/{name}/", { name })} mono field="value-path" placeholder="ws-main/anna" value={form.path} onChange={(v) => setForm((f) => ({ ...f, path: v }))} />
        <Field id="secrets/values/field" name={t("Field")} mono field="value-field" value={form.field} onChange={(v) => setForm((f) => ({ ...f, field: v }))} />
        <Choice id="secrets/values/kind" name={t("Value")} look="list" field="value-kind" value={form.generate ? "make" : "type"} onChange={(v) => setForm((f) => ({ ...f, generate: v === "make" }))}
          options={[{ value: "make", name: t("OpsTend makes a strong value (shown once)") }, { value: "type", name: t("I type it") }]} />
        {!form.generate && <Field id="secrets/values/value" name={t("Value")} mono type="password" autoComplete="off" field="value-value" value={form.value} onChange={(v) => setForm((f) => ({ ...f, value: v }))} />}
        <div className="row"><Button id="secrets/values/store" name={t("Store")} effect="change" by="person" call="POST /api/secrets/apps/{}/values" submit
          disabled={(!form.path.trim() || !form.field.trim() || (!form.generate && !form.value)) && t("Give a path, a field and a value.")} onPress={store} /></div>
      </form>
      {problem && <Note id="secrets/values/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
    </div>
  );
}

/** Before OpsTend can give itself the rights: OpenBao needs the local socket of its newer adapter, and restarts once for it. */
function UpdateFirst({ rights }: { rights: Rights }) {
  const t = useT();
  const title = t("OpsTend needs more rights in OpenBao once: update OpenBao first");
  const how = t("OpsTend gives itself these rights through a local socket of OpenBao that only root on its host reaches. The newer version of OpenBao's adapter adds that socket: approve its update on OpenBao's page. OpenBao restarts once and is sealed after it.");
  const after = rights.unseal === "auto" ? t("OpsTend unseals it again by itself.") : t("Unseal it again afterwards on this page; until then applications that need a secret cannot start.");
  return (
    <div className="banner warn stack" data-testid="more-rights">
      <Text id="secrets/rights/update" name={title} value={`${how} ${after}`}>
        <b>{title}</b>
        <p className="small">{how}</p>
        <p className="small">{after}</p>
      </Text>
      <div><Link id="secrets/rights/open" name={t("Open OpenBao's page")} to={`/apps/${rights.workload}`} look="plain" /></div>
    </div>
  );
}

/** Once: OpsTend's own policy in OpenBao gets the rights to manage these accesses. */
function MoreRights({ rights, onDone }: { rights: Rights; onDone: () => void }) {
  const t = useT();
  const tn = useTn();
  const [keys, setKeys] = useState("");
  const [restart, setRestart] = useState(false);
  const [taskId, setTaskId] = useState<string | null>(null);
  const { problem, call } = useCall();
  const task = useTask(taskId);
  const finished = task?.state === "done";
  useEffect(() => { if (finished) onDone(); }, [finished, onDone]);
  const said = (title: string, text: string, more?: ReactNode) => (
    <Text id="secrets/rights/about" name={title} value={text}><b>{title}</b><p className="small">{text}</p>{more}</Text>
  );
  if (rights.provider !== "managed") {
    return (
      <div className="banner warn stack" data-testid="more-rights">
        {said(t("OpsTend needs more rights in your OpenBao or Vault"), t("Add these lines to the policy of OpsTend's AppRole there; then this page lets you create accesses."), <pre className="mono small">{rights.lines}</pre>)}
      </div>
    );
  }
  const start = () => call(async () => {
    const started = await api.post<Task>("/api/secrets/rights", { shares: words(keys), restart });
    setKeys("");
    setTaskId(started.id);
  });
  return (
    <form className="banner stack" data-testid="more-rights" onSubmit={(e) => { e.preventDefault(); void start(); }}>
      {said(t("OpsTend needs more rights in OpenBao once"), t("OpenBao was set up before OpsTend could manage these accesses. The agent on OpenBao's host makes a one-time root token with the unseal keys over OpenBao's local socket, writes OpsTend's own policy, and revokes the token at once - also if a step fails. The token never leaves that host; nothing of the keys or the token is kept."))}
      {rights.unseal === "manual" && <Field id="secrets/rights/keys" name={tn("Give {count} unseal key", "Give {count} unseal keys", rights.threshold)} type="password" lines={2} mono autoComplete="off" field="rights-shares" value={keys} onChange={setKeys} />}
      <Switch id="secrets/rights/restart" name={t("Cancel a root token generation that is under way")} field="rights-restart" on={restart} onChange={setRestart} />
      {problem && <Note id="secrets/rights/why" name={t("Why nothing changed")} text={problem} tone="warn" />}
      {task && <TaskSteps task={task} />}
      <div><Button id="secrets/rights/give" name={t("Give OpsTend the rights")} look="primary" effect="change" by="person" call="POST /api/secrets/rights" submit
        busy={task?.state === "running"} disabled={rights.unseal === "manual" && !keys.trim() && t("Paste an unseal key first.")} onPress={start} /></div>
    </form>
  );
}
