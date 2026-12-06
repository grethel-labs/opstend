import { useEffect, useState } from "react";
import { ConfirmYourself } from "./Users";
import { api } from "../api";
import { Copy } from "../components/Copy";
import { Icon } from "../components/Icon";
import { Card, Dialog, Loading, Pill } from "../components/ui";
import { ONLINE_DEMO } from "../mode";
import { size, useCan, useData, useLang, useT, when } from "../lib";

export type OwnBackupState = {
  stale: boolean;
  ready: boolean;
  kit: { created_at: string } | null;
  latest: { name: string; created: string; bytes: number } | null;
  nodes: { id: string; name: string; site: string; external: boolean; copy: string | null; current: boolean }[];
  places_with_current_copy: number;
  outside: { state: "copied" | "failed"; name: string; at: string; to: string; error?: string } | null;
};

/** OpsTend's own state: the recovery code and the encrypted copies on the nodes. */
export function OwnBackup() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<OwnBackupState>(isAdmin ? "/api/disaster" : null, ["tick"]);
  const [asking, setAsking] = useState(false);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!isAdmin) return <div className="banner">{t("Only administrators can manage OpsTend's own backup.")}</div>;
  if (!data) return <Loading />;

  async function run(action: () => Promise<void>) {
    setError(null);
    setBusy(true);
    try {
      await action();
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
    setBusy(false);
  }
  const create = () => run(async () => {
    const made = await api.post<{ code: string }>("/api/disaster/kit", { your_password: password });
    setPassword("");
    setAsking(false);
    setCode(made.code);
  });
  const close = () => { setAsking(false); setPassword(""); setError(null); };
  const download = !ONLINE_DEMO && data.latest && (
    <a className="btn" href="/api/disaster/copy" download><Icon name="download" size={14} />{t("Download newest copy")}</a>
  );

  return (
    <>
      <Card title={t("OpsTend's own backup")} sub={t("Accounts, settings, apps and stored secrets, encrypted. It is what brings OpsTend back when too many controllers are lost.")}>
        <div className="stack">
          {error && !asking && <div className="banner warn small">{error}</div>}
          {code && (
            <div className="stack">
              <div className="banner warn small">{t("This is your recovery code. It is shown only now, and OpsTend does not keep it. Without it, nobody can open a copy. Put it in your password manager or write it down, and keep it outside the fleet.")}</div>
              <Copy value={code} label={t("Recovery code")} />
              <div className="row">
                {download}
                <button className="btn primary" onClick={() => setCode(null)}>{t("I have saved the code")}</button>
              </div>
            </div>
          )}
          {!code && !data.kit && (
            <>
              <div className="banner warn small">{t("There is no recovery code yet. If the controllers are lost, OpsTend cannot be restored.")}</div>
              <div><button className="btn primary" onClick={() => setAsking(true)}>{t("Create recovery code")}</button></div>
            </>
          )}
          {!code && data.kit && (
            <>
              {data.stale
                ? <div className="banner warn small">{t("The newest copy is older than a day. Saving does not work; look at the log of the leading node.")}</div>
                : data.latest && <div className="banner ok small">{t("Last saved: {when}. Copies are made by themselves after changes and at least once a day.", { when: when(data.latest.created, lang) })}</div>}
              <div className="muted small">
                {t("Recovery code created: {when}.", { when: when(data.kit.created_at, lang) })}
                {data.latest && <> {t("Newest copy: {size}.", { size: size(data.latest.bytes) })}</>}
              </div>
              <div className="row">
                <button className="btn primary" disabled={busy} onClick={() => run(async () => { await api.post("/api/disaster/copy"); })}>{t("Save now")}</button>
                {download}
                <button className="btn ghost" onClick={() => setAsking(true)}>{t("New recovery code")}</button>
              </div>
            </>
          )}
        </div>
      </Card>

      {data.kit && (
        <Card title={t("Where copies are")} sub={t("Every node keeps the newest copy. It cannot read it. Places with a current copy: {count}.", { count: data.places_with_current_copy })} flush>
          {(data.outside || data.places_with_current_copy <= 1) && (
            <div className="body">
              {data.outside?.state === "copied"
                ? <div className="banner ok small">{t("Also outside the fleet, with the backups of your applications: {to}, {when}.", { to: data.outside.to, when: when(data.outside.at, lang) })}</div>
                : data.outside?.state === "failed"
                  ? <div className="banner warn small">{t("The copy could not go outside the fleet ({to}): {reason}", { to: data.outside.to, reason: data.outside.error ?? "–" })}</div>
                  : <div className="banner warn small">{t("All copies are at one place. If it is lost (fire, theft, a broken single machine), so are they. Set up Off-site: the newest copy then goes along with the backups of your applications. Or download it now and then and keep it elsewhere.")}</div>}
            </div>
          )}
          <div className="table-wrap" tabIndex={0}><table>
            <thead><tr><th>{t("Node")}</th><th>{t("Site")}</th><th>{t("Saved copy")}</th></tr></thead>
            <tbody>{data.nodes.map((n) => (
              <tr key={n.id}>
                <td><b>{n.name}</b>{n.external && <span className="sub">{t("external")}</span>}</td>
                <td>{n.site}</td>
                <td>{n.current ? <Pill state="ok">{t("Current")}</Pill> : n.copy ? <Pill state="warning">{t("Older")}</Pill> : <Pill state="unknown">{t("None yet")}</Pill>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        </Card>
      )}

      <DataKeyCard />

      <Card title={t("When something is lost")}>
        <div className="stack small">
          <p>{t("Most controllers are gone, but one still runs: on it, give up the others. Nothing is lost.")}</p>
          <Copy value="sudo opstend recovery quorum" label={t("Command to continue with one controller")} />
          <p>{t("No controller is left: install OpsTend on a fresh machine and restore a copy with the recovery code.")}</p>
          <Copy value="sudo opstend recovery restore opstend-state-….opr" label={t("Command to restore a copy")} />
          <p>{t("With storage outside the fleet set up, the fresh machine's first screen brings the copy back from there: choose Restore my OpsTend. Without a browser, `sudo opstend recovery fetch` does it.")}</p>
          <p className="muted">{t("Copies are in the folder recovery inside the data directory of every node. Restoring brings back OpsTend itself; the data of your apps comes back from their own backups.")}</p>
        </div>
      </Card>

      {asking && (
        <Dialog open onClose={close} title={data.kit ? t("New recovery code") : t("Create recovery code")}
          footer={<><button className="btn" onClick={close}>{t("Cancel")}</button>
            <button className="btn primary" disabled={busy || !password} onClick={create}>{t("Create")}</button></>}>
          <div className="stack">
            {error && <div className="banner warn small">{error}</div>}
            {data.kit && <p className="small">{t("New copies are then opened with the new code. Older copies still need the old one.")}</p>}
            <ConfirmYourself name="account-password" label={t("Your password")} value={password} onChange={setPassword} />
          </div>
        </Dialog>
      )}
    </>
  );
}

type KeyState = { id: string; secrets: number; rotated_at: string | null; rotating: boolean; waiting_for: string[]; blockers: string[] };

/** The key every stored secret is sealed with, and replacing it. */
function DataKeyCard() {
  const t = useT();
  const lang = useLang();
  const { data, reload } = useData<KeyState>("/api/data-key", ["tick"]);
  const [asking, setAsking] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  // The steps happen within seconds and are not all announced: look again meanwhile.
  useEffect(() => {
    if (!data?.rotating) return;
    const timer = window.setInterval(reload, 2000);
    return () => window.clearInterval(timer);
  }, [data?.rotating, reload]);
  if (!data) return null;
  const replace = async () => {
    setError(null);
    try {
      await api.post("/api/data-key/replace", { your_password: password });
      setPassword("");
      setAsking(false);
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  };
  const close = () => { setAsking(false); setPassword(""); setError(null); };
  return (
    <Card title={t("Key for stored secrets")} sub={t("Passwords and keys that OpsTend stores are encrypted with one key. Every machine that keeps the cluster's data has it.")}>
      <div className="stack">
        {data.rotating
          ? <div className="banner info small" role="status"><span className="spinner" /> {data.waiting_for.length
              ? t("Replacing the key. Waiting for {names}.", { names: data.waiting_for.join(", ") })
              : t("Replacing the key …")}</div>
          : <div>{data.rotated_at ? t("Last replaced {when}.", { when: when(data.rotated_at, lang) }) : t("Never replaced so far.")}</div>}
        <div className="muted small">{t("Stored secrets: {count}. Key: {id}", { count: data.secrets, id: data.id })}</div>
        {data.blockers.map((b) => <div key={b} className="banner warn small">{b}</div>)}
        <div><button className="btn" disabled={data.rotating || data.blockers.length > 0} onClick={() => setAsking(true)}>{t("Replace the key")}</button></div>
      </div>
      {asking && (
        <Dialog open onClose={close} title={t("Replace the key")}
          footer={<><button className="btn" onClick={close}>{t("Cancel")}</button>
            <button className="btn primary" disabled={!password} onClick={replace}>{t("Replace")}</button></>}>
          <div className="stack">
            {error && <div className="banner warn small">{error}</div>}
            <p className="small">{t("Do this after removing a machine you no longer trust. All stored secrets are encrypted with a new key, without interrupting your applications.")}</p>
            <div className="banner warn small">{t("It does not make secret again what somebody may already have read. Change those passwords themselves.")}</div>
            <ConfirmYourself name="key-password" label={t("Your password")} value={password} onChange={setPassword} />
          </div>
        </Dialog>
      )}
    </Card>
  );
}
