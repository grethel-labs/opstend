// OpsTend's own state: the recovery code, the encrypted copies on the nodes and outside the
// fleet, the key for stored secrets, and what to do when something is lost.
import { useEffect, useState } from "react";
import { api } from "../api";
import { AuditYears } from "../components/AuditYears";
import { Copy } from "../components/Copy";
import { Loading } from "../components/Loading";
import { Button, Dialog, Link, Section, State, Table, Text, type ActionResult, Waits } from "../elements";
import { ONLINE_DEMO } from "../mode";
import { size, useCan, useData, useLang, useT, useTn, when } from "../lib";
import { Flow, type Thing } from "../look/drawings";
import { Note } from "./storage/common";
import { ConfirmYourself } from "./Users";

export type OwnBackupState = {
  stale: boolean;
  ready: boolean;
  kit: { created_at: string } | null;
  latest: { name: string; created: string; bytes: number } | null;
  nodes: { id: string; name: string; site: string; external: boolean; copy: string | null; current: boolean }[];
  places_with_current_copy: number;
  audit_missing: string[];
  audit_cut: string[];
  outside: { state: "copied" | "failed"; name: string; at: string; to: string; error?: string } | null;
};

export function OwnBackup() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload, error: loadError } = useData<OwnBackupState>(isAdmin ? "/api/disaster" : null, ["tick"]);
  const [asking, setAsking] = useState(false);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!isAdmin) return <Note id="own-backup/only-admins" tone="info">{t("Only administrators can manage OpsTend's own backup.")}</Note>;
  if (loadError && !data) return <Note id="own-backup/load-error" alert>{loadError}</Note>;
  if (!data) return <Loading />;

  async function run(action: () => Promise<void>): Promise<ActionResult> {
    setError(null);
    setBusy(true);
    try {
      await action();
      reload();
      setBusy(false);
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      setBusy(false);
      return { ok: false, reason };
    }
  }
  const create = () => run(async () => {
    const made = await api.post<{ code: string }>("/api/disaster/kit", { your_password: password });
    setPassword("");
    setAsking(false);
    setCode(made.code);
  });
  const close = () => { setAsking(false); setPassword(""); setError(null); };
  const download = !ONLINE_DEMO && data.latest && <Link id="own-backup/download" name={t("Download newest copy")} href="/api/disaster/copy" look="plain" icon="download" />;

  return (
    <>
      <Section id="own-backup" name={t("OpsTend's own backup")} sub={t("Accounts, settings, apps and stored secrets, encrypted. It is what brings OpsTend back when too many controllers are lost.")}>
        <div className="stack">
          {error && !asking && <Note id="own-backup/error" alert>{error}</Note>}
          {code && (
            <div className="stack">
              <Note id="own-backup/code-shown">{t("This is your recovery code. It is shown only now, and OpsTend does not keep it. Without it, nobody can open a copy. Put it in your password manager or write it down, and keep it outside the fleet.")}</Note>
              <Copy value={code} label={t("Recovery code")} />
              <div className="row">
                {download}
                <Button id="own-backup/code-saved" name={t("I have saved the code")} look="primary" effect="look" onPress={() => setCode(null)} />
              </div>
            </div>
          )}
          {!code && !data.kit && (
            <>
              <Note id="own-backup/no-code">{t("There is no recovery code yet. If the controllers are lost, OpsTend cannot be restored.")}</Note>
              <div><Button id="own-backup/create" name={t("Create recovery code")} look="primary" effect="look" onPress={() => setAsking(true)} /></div>
            </>
          )}
          {!code && data.kit && (
            <>
              {data.stale
                ? <Note id="own-backup/stale">{t("The newest copy is older than a day. Saving does not work; look at the log of the leading node.")}</Note>
                : data.latest && <Note id="own-backup/saved" tone="ok">{t("Last saved: {when}. Copies are made by themselves after changes and at least once a day.", { when: when(data.latest.created, lang) })}</Note>}
              <Text id="own-backup/made" name={t("Recovery code")} quiet>
                {`${t("Recovery code created: {when}.", { when: when(data.kit.created_at, lang) })}${data.latest ? ` ${t("Newest copy: {size}.", { size: size(data.latest.bytes) })}` : ""}`}
              </Text>
              <div className="row">
                <Button id="own-backup/save-now" name={t("Save now")} look="primary" effect="change" call="POST /api/disaster/copy" busy={busy} onPress={() => run(async () => { await api.post("/api/disaster/copy"); })} />
                {download}
                <Button id="own-backup/new-code" name={t("New recovery code")} look="quiet" effect="look" onPress={() => setAsking(true)} />
              </div>
            </>
          )}
        </div>
      </Section>

      {data.kit && <Places data={data} />}
      <AuditYears />
      <DataKey />
      <Lost />

      <Dialog id="own-backup/code-dialog" name={data.kit ? t("New recovery code") : t("Create recovery code")} open={asking} onClose={close}
        footer={<><Button id="own-backup/code-dialog/cancel" name={t("Cancel")} effect="look" onPress={close} />
          <Button id="own-backup/code-dialog/create" name={t("Create")} look="primary" effect="change" by="person" call="POST /api/disaster/kit" disabled={busy ? t("Loading …") : !password && t("Enter your password first.")} onPress={create} /></>}>
        <div className="stack">
          {error && <Note id="own-backup/code-dialog/error" alert>{error}</Note>}
          {data.kit && <p className="small">{t("New copies are then opened with the new code. Older copies still need the old one.")}</p>}
          <ConfirmYourself name="account-password" label={t("Your password")} value={password} onChange={setPassword} />
        </div>
      </Dialog>
    </>
  );
}

/** Where the copies are, drawn and listed. */
function Places({ data }: { data: OwnBackupState }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const current = data.nodes.filter((n) => n.current);
  const outside = data.outside?.state === "copied";
  const things: Thing[] = data.nodes.map((n) => ({
    key: n.id, name: n.name, note: n.external ? `${n.site} · ${t("external")}` : n.site,
    state: n.current ? { tone: "ok", word: t("Current") } : n.copy ? { tone: "warn", word: t("Older") } : { tone: "plain", word: t("None yet") },
  }));
  const away: Thing = outside
    ? { key: "outside", name: data.outside!.to, note: when(data.outside!.at, lang), state: { tone: "ok", word: t("Outside") } }
    : { key: "outside", name: t("Outside the fleet"), note: t("No copy there yet."), state: { tone: "warn", word: data.outside?.state === "failed" ? t("failed") : t("Empty") } };
  const label = t("OpsTend saves a copy of its state on {nodes}; {current} of them have a current one.", { nodes: tn("{count} node", "{count} nodes", data.nodes.length), current: String(current.length) });
  return (
    <Section id="own-backup/places" name={t("Where copies are")} sub={t("Every node keeps the newest copy. It cannot read it. Places with a current copy: {count}.", { count: data.places_with_current_copy })}>
      <div className="stack">
        <Flow label={label} stages={[{ things: [{ key: "state", name: "OpsTend", note: t("its own state") }] }, { by: t("encrypted copies"), things }, { by: outside ? t("with your backups") : undefined, things: [away] }]} />
        {(data.outside || data.places_with_current_copy <= 1) && (
          data.outside?.state === "copied"
            ? <Note id="own-backup/places/outside" tone="ok">{t("Also outside the fleet, with the backups of your applications: {to}, {when}.", { to: data.outside.to, when: when(data.outside.at, lang) })}</Note>
            : data.outside?.state === "failed"
              ? <Note id="own-backup/places/outside">{t("The copy could not go outside the fleet ({to}): {reason}", { to: data.outside.to, reason: data.outside.error ?? "–" })}</Note>
              : <Note id="own-backup/places/one-place">{t("All copies are at one place. If it is lost (fire, theft, a broken single machine), so are they. Set up Storage: the newest copy then goes along with the backups of your applications. Or download it now and then and keep it elsewhere.")}</Note>
        )}
        {!!data.audit_missing?.length && <Note id="own-backup/places/audit-missing">{t("The newest copy does not contain the audit log of: {nodes}. It goes into a later copy once the node answers and runs a current version.", { nodes: data.audit_missing.join(", ") })}</Note>}
        {!!data.audit_cut?.length && <Note id="own-backup/places/audit-cut" tone="info">{t("The audit log of {nodes} is too large for the copy: only its newest part is in it.", { nodes: data.audit_cut.join(", ") })}</Note>}
        <Table id="own-backup/nodes" name={t("Nodes")} items={data.nodes} idOf={(n) => n.id} nameOf={(n) => n.name}
          columns={[
            { key: "node", name: t("Node"), cell: (n) => <><b>{n.name}</b>{n.external && <span className="sub">{t("external")}</span>}</> },
            { key: "site", name: t("Site"), cell: (n) => n.site },
            { key: "copy", name: t("Saved copy"), cell: (n) => (n.current ? <State tone="ok">{t("Current")}</State> : n.copy ? <State tone="warn">{t("Older")}</State> : <State tone="plain">{t("None yet")}</State>) },
          ]} />
      </div>
    </Section>
  );
}

function Lost() {
  const t = useT();
  const say = (id: string, text: string) => <Text id={`own-backup/lost/${id}`} name={t("What to do")} value={text}>{text}</Text>;
  return (
    <Section id="own-backup/lost" name={t("When something is lost")}>
      <div className="stack small">
        {say("one-left", t("Most controllers are gone, but one still runs: on it, give up the others. Nothing is lost."))}
        <Copy value="sudo opstend recovery quorum" label={t("Command to continue with one controller")} />
        {say("none-left", t("No controller is left: install OpsTend on a fresh machine and restore a copy with the recovery code."))}
        <Copy value="sudo opstend recovery restore opstend-state-….opr" label={t("Command to restore a copy")} />
        {say("from-outside", t("With storage outside the fleet set up, the fresh machine's first screen brings the copy back from there: choose Restore my OpsTend. Without a browser, `sudo opstend recovery fetch` does it."))}
        <div className="muted">{say("folder", t("Copies are in the folder recovery inside the data directory of every node. Restoring brings back OpsTend itself; the data of your apps comes back from their own backups."))}</div>
      </div>
    </Section>
  );
}

type KeyState = { id: string; secrets: number; rotated_at: string | null; rotating: boolean; waiting_for: string[]; blockers: string[] };

/** The key every stored secret is sealed with, and replacing it. */
function DataKey() {
  const t = useT();
  const lang = useLang();
  const { data, reload, waiting: unanswered } = useData<KeyState>("/api/data-key", ["tick"]);
  const [asking, setAsking] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  // The steps happen within seconds and are not all announced: look again meanwhile.
  useEffect(() => {
    if (!data?.rotating) return;
    const timer = window.setInterval(reload, 2000);
    return () => window.clearInterval(timer);
  }, [data?.rotating, reload]);
  if (!data) return <Waits on={unanswered} />;
  async function replace(): Promise<ActionResult> {
    setError(null);
    try {
      await api.post("/api/data-key/replace", { your_password: password });
      setPassword("");
      setAsking(false);
      reload();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  const close = () => { setAsking(false); setPassword(""); setError(null); };
  const waiting = data.waiting_for.length ? t("Replacing the key. Waiting for {names}.", { names: data.waiting_for.join(", ") }) : t("Replacing the key …");
  return (
    <Section id="data-key" name={t("Key for stored secrets")} sub={t("Passwords and keys that OpsTend stores are encrypted with one key. Every machine that keeps the cluster's data has it.")}>
      <div className="stack">
        {data.rotating
          ? <Text id="data-key/running" name={t("Notice")} value={waiting}><div className="banner info small" role="status"><span className="spinner" /> {waiting}</div></Text>
          : <Text id="data-key/last" name={t("Last replaced")}>{data.rotated_at ? t("Last replaced {when}.", { when: when(data.rotated_at, lang) }) : t("Never replaced so far.")}</Text>}
        <Text id="data-key/secrets" name={t("Stored secrets")} quiet>{t("Stored secrets: {count}. Key: {id}", { count: data.secrets, id: data.id })}</Text>
        {data.blockers.map((b, i) => <Note key={b} id={`data-key/blocker/${i}`}>{b}</Note>)}
        <div><Button id="data-key/replace" name={t("Replace the key")} effect="look" disabled={(data.rotating && waiting) || data.blockers[0]} onPress={() => setAsking(true)} /></div>
      </div>
      <Dialog id="data-key/dialog" name={t("Replace the key")} open={asking} onClose={close}
        footer={<><Button id="data-key/dialog/cancel" name={t("Cancel")} effect="look" onPress={close} />
          <Button id="data-key/dialog/replace" name={t("Replace")} look="primary" effect="change" by="person" call="POST /api/data-key/replace" disabled={!password && t("Enter your password first.")} onPress={replace} /></>}>
        <div className="stack">
          {error && <Note id="data-key/dialog/error" alert>{error}</Note>}
          <p className="small">{t("Do this after removing a machine you no longer trust. All stored secrets are encrypted with a new key, without interrupting your applications.")}</p>
          <div className="banner warn small">{t("It does not make secret again what somebody may already have read. Change those passwords themselves.")}</div>
          <ConfirmYourself name="key-password" label={t("Your password")} value={password} onChange={setPassword} />
        </div>
      </Dialog>
    </Section>
  );
}
