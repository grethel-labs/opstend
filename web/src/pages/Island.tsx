// Island mode: what this node does for its own machine while it is cut off, and its journal.
import { useState } from "react";
import { api, type IslandEntry, type IslandStatus } from "../api";
import { Note } from "../components/Note";
import { Loading } from "../components/Loading";
import { Button, Link, List, Section, State, Table, Text, type ActionResult } from "../elements";
import { useCan, useData, useLang, useT, useTn, type Island } from "../lib";
import { Flow } from "../look/drawings";
import { Icon } from "../components/Icon";
import "./care.css";

/** On every page while this node is cut off from the cluster. */
export function IslandBanner({ island, journal = true }: { island: Island; journal?: boolean }) {
  const t = useT();
  const lang = useLang();
  const at = (iso: string | null) => (iso ? new Date(iso).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" }) : "–");
  const words = t("Cut off from the cluster since {since}. Showing the state from {state}. OpsTend acts only for this machine, within your automation rules.", { since: at(island.since), state: at(island.state_from) });
  return (
    <div className="banner warn" role="alert" data-testid="island-banner">
      <Icon name="alert" />
      <Text id="island/banner" name={t("Cut off")} value={words}><span>{words}</span></Text>
      {journal && <Link id="island/banner/journal" name={t("Journal")} to="/island" look="plain" small />}
    </div>
  );
}

const entryKey = (e: IslandEntry) => `${e.node ?? "here"}-${e.seq}`;

/** What cut-off nodes did, as a list of entries (this node's journal or the cluster's history). */
export function IslandEntries({ entries, nodes }: { entries: IslandEntry[]; nodes?: boolean }) {
  const t = useT();
  const lang = useLang();
  return (
    <Table id={nodes ? "island/history" : "island/journal"} name={nodes ? t("What nodes did while cut off") : t("Journal of this node")}
      items={entries} idOf={entryKey} nameOf={(e) => e.text} empty={t("Nothing recorded.")}
      columns={[
        { key: "time", name: t("Time"), numbers: true, cell: (e) => <span className="small">{new Date(e.at).toLocaleString(lang)}</span> },
        ...(nodes ? [{ key: "node", name: t("Node"), cell: (e: IslandEntry) => e.node_name ?? e.node }] : []),
        { key: "what", name: t("What"), cell: (e) => <>{e.text}{e.ok === false && <> <State tone="bad">{t("failed")}</State></>}</> },
        { key: "who", name: t("Who"), cell: (e) => <span className="small">{e.by || "OpsTend"}</span> },
      ]} />
  );
}

export function IslandPage() {
  const t = useT();
  const tn = useTn();
  const canAct = useCan("operator");
  const { data, reload, error } = useData<IslandStatus>("/api/island");
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<{ text: string; ok: boolean } | null>(null);
  if (error && !data) return <Note id="island/load-error" alert>{error}</Note>;
  if (!data) return <Loading />;
  async function act(app: string, what: "restart" | "backup"): Promise<ActionResult> {
    setBusy(`${app}:${what}`);
    setMessage(null);
    try {
      const done = await api.post<{ done: boolean; detail?: string }>(`/api/island/apps/${encodeURIComponent(app)}/${what}`);
      const said = done.done ? t("Done. It is recorded in the journal.") : done.detail ?? t("That did not work");
      setMessage({ text: said, ok: done.done });
      return done.done ? { ok: true } : { ok: false, reason: said };
    } catch (e) {
      const reason = String((e as Error).message);
      setMessage({ text: reason, ok: false });
      return { ok: false, reason };
    } finally {
      setBusy(null);
      reload();
    }
  }
  return (
    <>
      <div className="page-head care-head">
        <div>
          <h1>{t("Cut off from the cluster")}</h1>
          <Text id="island/about" name={t("Island mode")} quiet>{t("When a node hears no leader for 90 seconds, it looks after its own machine only, within your automation rules, and records what it does. Once it reaches the cluster again, it hands this journal to the cluster's history.")}</Text>
        </div>
        <State tone={data.active ? "warn" : "ok"}>{data.active ? t("Cut off") : t("Connected")}</State>
      </div>
      <Flow label={data.active ? t("This node is cut off from the cluster and looks after its own machine.") : t("This node is connected to the cluster.")}
        stages={[
          { things: [{ key: "node", name: data.node.name, note: t("This node"), state: data.active ? { tone: "warn", word: t("Cut off") } : { tone: "ok", word: t("Connected") } }] },
          { by: data.active ? t("no connection") : t("reports"), things: [{ key: "cluster", name: t("The cluster"), note: data.waiting > 0 && !data.active ? t("Handed to the cluster as soon as it answers.") : undefined }] },
        ]} />
      {message && <div role="status"><Note id="island/said" tone={message.ok ? "ok" : "warn"}>{message.text}</Note></div>}
      {data.active && (
        <div className="grid cols-2">
          <Section id="island/now" name={t("What this node does now")}>
            <ul className="stack small">
              <li>{!data.rules_known ? t("The automation rules are not known on this machine, so it changes nothing.")
                : data.kill_switch ? t("The kill switch is on, so it changes nothing.")
                  : data.restarts ? t("It restarts an application of this machine after three failed checks, within the retry budget and cooldown.")
                    : t("Your automation rules want a person to restart applications. Operators can do it here.")}</li>
              <li>{t("It rebuilds the firewall around the applications of this machine.")}</li>
              <li>{data.backups ? t("It backs up the applications of this machine to this same machine at their usual times.") : t("Backups while cut off are turned off in your automation rules.")}</li>
            </ul>
          </Section>
          <Section id="island/never" name={t("What it never does")}>
            <ul className="stack small">
              <li>{t("Change the cluster's data, other machines, members, roles, secrets, accounts, networks or adapters.")}</li>
              <li>{t("Approve or run jobs that need a person, or start applications that belong to other hosts.")}</li>
            </ul>
          </Section>
        </div>
      )}
      {data.active && data.backups && (
        <div role="note"><Note id="island/same-machine" tone="info">{t("A copy on the same machine does not protect against losing the machine. The cluster's backups go on once it is reachable again.")}</Note></div>
      )}
      {data.active && (
        <Section id="island/apps" name={t("Applications of this machine")}>
          <List id="island/apps/list" name={t("Applications of this machine")} items={data.apps} idOf={(a) => a.id} nameOf={(a) => a.name} empty={t("No applications run on this machine.")}>
            {(a) => (
              <div className="stack small wide-line">
                <div className="row between">
                  <b>{a.name}</b>
                  <span className="muted">{a.checks.length === 0 ? t("Not checked yet") : a.checks[a.checks.length - 1] === "healthy" ? t("Last check passed") : t("Last check failed")}</span>
                </div>
                {a.backups.length > 0 && <span className="muted">{t("Copies made while cut off: {count}", { count: a.backups.length })}</span>}
                {canAct && (
                  <div className="row">
                    <Button id={`island/apps/list/${a.id}/restart`} name={t("Restart on this machine")} icon="refresh" small effect="change" by="person" call="POST /api/island/apps/{}/{}" disabled={busy !== null && t("Loading …")} onPress={() => act(a.id, "restart")} />
                    {data.backups && <Button id={`island/apps/list/${a.id}/backup`} name={t("Back up to this machine now")} small effect="change" by="person" call="POST /api/island/apps/{}/{}" disabled={busy !== null && t("Loading …")} onPress={() => act(a.id, "backup")} />}
                  </div>
                )}
              </div>
            )}
          </List>
        </Section>
      )}
      <Section id="island/journal-box" name={t("Journal of this node")} sub={data.waiting > 0 && !data.active ? t("Handed to the cluster as soon as it answers.") : undefined}>
        <IslandEntries entries={data.journal} />
        {data.dropped > 0 && <Text id="island/dropped" name={t("Dropped entries")} quiet>{tn("One older entry did not fit and was dropped.", "{count} older entries did not fit and were dropped.", data.dropped)}</Text>}
      </Section>
      <Section id="island/history-box" name={t("What nodes did while cut off")}>
        <IslandEntries entries={data.history} nodes />
      </Section>
    </>
  );
}
