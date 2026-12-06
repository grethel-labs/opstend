import { useState } from "react";
import { api, type IslandEntry, type IslandStatus } from "../api";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading, Pill } from "../components/ui";
import { href, useCan, useData, useLang, useT, type Island } from "../lib";

/** On every page while this node is cut off from the cluster. */
export function IslandBanner({ island, journal = true }: { island: Island; journal?: boolean }) {
  const t = useT();
  const lang = useLang();
  const at = (iso: string | null) => (iso ? new Date(iso).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" }) : "–");
  return (
    <div className="banner warn" role="alert" data-testid="island-banner">
      <Icon name="alert" />
      <span>{t("Cut off from the cluster since {since}. Showing the state from {state}. OpsTend acts only for this machine, within your automation rules.", { since: at(island.since), state: at(island.state_from) })}</span>
      {journal && <a className="btn small" href={href("/island")}>{t("Journal")}</a>}
    </div>
  );
}

/** What cut-off nodes did, as a list of entries (this node's journal or the cluster's history). */
export function IslandEntries({ entries, nodes }: { entries: IslandEntry[]; nodes?: boolean }) {
  const t = useT();
  const lang = useLang();
  if (entries.length === 0) return <Empty>{t("Nothing recorded.")}</Empty>;
  return (
    <div className="table-wrap" tabIndex={0}><table>
      <thead><tr><th>{t("Time")}</th>{nodes && <th>{t("Node")}</th>}<th>{t("What")}</th><th>{t("Who")}</th></tr></thead>
      <tbody>{entries.map((e) => (
        <tr key={`${e.node ?? ""}-${e.seq}`}>
          <td className="num small">{new Date(e.at).toLocaleString(lang)}</td>
          {nodes && <td>{e.node_name ?? e.node}</td>}
          <td>{e.text}{e.ok === false && <> <Pill state="failed">{t("failed")}</Pill></>}</td>
          <td className="small">{e.by || "OpsTend"}</td>
        </tr>
      ))}</tbody>
    </table></div>
  );
}

/** Island mode: what this node does for its own machine while it is cut off, and its journal. */
export function IslandPage() {
  const t = useT();
  const canAct = useCan("operator");
  const { data, reload } = useData<IslandStatus>("/api/island");
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  if (!data) return <Loading />;
  async function act(app: string, what: "restart" | "backup") {
    setBusy(`${app}:${what}`);
    setMessage(null);
    try {
      const done = await api.post<{ done: boolean; detail?: string }>(`/api/island/apps/${encodeURIComponent(app)}/${what}`);
      setMessage(done.done ? t("Done. It is recorded in the journal.") : done.detail ?? t("That did not work"));
    } catch (e) {
      setMessage(String((e as Error).message));
    } finally {
      setBusy(null);
      reload();
    }
  }
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t("Cut off from the cluster")}</h1>
          <p className="muted">{t("When a node hears no leader for 90 seconds, it looks after its own machine only, within your automation rules, and records what it does. Once it reaches the cluster again, it hands this journal to the cluster's history.")}</p>
        </div>
        <Pill state={data.active ? "warning" : "ok"}>{data.active ? t("Cut off") : t("Connected")}</Pill>
      </div>
      {message && <div className="banner">{message}</div>}
      {data.active && (
        <div className="grid cols-2">
          <Card title={t("What this node does now")}>
            <ul className="stack small">
              <li>{!data.rules_known ? t("The automation rules are not known on this machine, so it changes nothing.")
                : data.kill_switch ? t("The kill switch is on, so it changes nothing.")
                  : data.restarts ? t("It restarts an application of this machine after three failed checks, within the retry budget and cooldown.")
                    : t("Your automation rules want a person to restart applications. Operators can do it here.")}</li>
              <li>{t("It rebuilds the firewall around the applications of this machine.")}</li>
              <li>{data.backups ? t("It backs up the applications of this machine to this same machine at their usual times.") : t("Backups while cut off are turned off in your automation rules.")}</li>
            </ul>
          </Card>
          <Card title={t("What it never does")}>
            <ul className="stack small">
              <li>{t("Change the cluster's data, other machines, members, roles, secrets, accounts, networks or adapters.")}</li>
              <li>{t("Approve or run jobs that need a person, or start applications that belong to other hosts.")}</li>
            </ul>
          </Card>
        </div>
      )}
      {data.active && data.backups && (
        <div className="banner" role="note">{t("A copy on the same machine does not protect against losing the machine. The cluster's backups go on once it is reachable again.")}</div>
      )}
      {data.active && (
        <Card title={t("Applications of this machine")} flush>
          {data.apps.length === 0 ? <Empty>{t("No applications run on this machine.")}</Empty> : data.apps.map((a) => (
            <div key={a.id} className="item">
              <div className="row between">
                <span className="title">{a.name}</span>
                <span className="small muted">{a.checks.length === 0 ? t("Not checked yet") : a.checks[a.checks.length - 1] === "healthy" ? t("Last check passed") : t("Last check failed")}</span>
              </div>
              {a.backups.length > 0 && <div className="small muted">{t("Copies made while cut off: {count}", { count: a.backups.length })}</div>}
              {canAct && (
                <div className="row">
                  <button className="btn small" disabled={busy !== null} onClick={() => act(a.id, "restart")}><Icon name="refresh" size={14} />{t("Restart on this machine")}</button>
                  {data.backups && <button className="btn small" disabled={busy !== null} onClick={() => act(a.id, "backup")}>{t("Back up to this machine now")}</button>}
                </div>
              )}
            </div>
          ))}
        </Card>
      )}
      <Card title={t("Journal of this node")} sub={data.waiting > 0 && !data.active ? t("Handed to the cluster as soon as it answers.") : undefined} flush>
        <IslandEntries entries={data.journal} />
        {data.dropped > 0 && <div className="item small muted">{data.dropped === 1 ? t("One older entry did not fit and was dropped.") : t("{count} older entries did not fit and were dropped.", { count: data.dropped })}</div>}
      </Card>
      <Card title={t("What nodes did while cut off")} flush>
        <IslandEntries entries={data.history} nodes />
      </Card>
    </>
  );
}
