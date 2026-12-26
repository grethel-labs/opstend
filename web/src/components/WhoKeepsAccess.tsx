// Who keeps access to the Proxmox hosts: the networks OpsTend found, each with its reason, and
// what a person adds or takes out. Before the first enabling it is the step before the preview;
// afterwards the same list stays on the page. Nothing is changed from here: it ends in a job.
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { Button, Choice, Field, Link, List, Section, State, Text, type ActionResult } from "../elements";
import { useLang, useT, when } from "../lib";

export type Network = { network: string; why: string; kind: "person" | "host" | "opstend"; listed: boolean; job: string; named: boolean; yours: boolean; public: boolean };
type Offer = { network: string; name: string; why: string; seen: string | null; source: string; isolated: boolean };
type Service = { port: string; what: string; networks: string[] };
export type Access = { on: boolean; networks: Network[]; offers: Offer[]; left_out: string[]; services: Service[]; unread: string[]; unheard: string[]; confirm: Who; confirm_held: string };
type Who = "person" | "opstend";
type Networks = { management: string[]; management_remove: string[] };
export type Draft = Networks & { confirm?: Who; deadline?: number };

/** Minutes to confirm: what is set at first, the least and the most. OpsTend watches for two
 * minutes before it waits for a person (`firewall_confirm.py`). */
const MINUTES = { person: [10, 3, 30], opstend: [5, 1, 60] } as const;

const none: Networks = { management: [], management_remove: [] };
const key = (network: string) => network.replace("/", "_");

/** `change` is what is asked for besides the networks: turning the firewall on. Without it the
 * list is changed while the firewall is on. `node`: a node takes its networks from the datacenter. */
export function WhoKeepsAccess({ id, cluster, change, node = false, version, busy, onPrepare, onCancel, onDatacenter }: {
  id: string; cluster: string; change?: Record<string, unknown>; node?: boolean; version?: string; busy: boolean;
  onPrepare: (draft: Draft) => Promise<ActionResult>; onCancel?: () => void; onDatacenter?: () => void;
}) {
  const t = useT();
  const lang = useLang();
  const [draft, setDraft] = useState(none);
  const [access, setAccess] = useState<Access | null>(null);
  const [typed, setTyped] = useState("");
  const [problem, setProblem] = useState("");
  const [asking, setAsking] = useState(false);
  const [chosen, setChosen] = useState<Who | null>(null);
  const [typedMinutes, setMinutes] = useState<string | null>(null);
  const latest = useRef(0);
  const first = change !== undefined;
  const wanted = JSON.stringify(change ?? { scope: "cluster" });

  /** What the server says about this draft. Only one it accepts becomes the draft. */
  async function ask(next: Networks): Promise<boolean> {
    const turn = ++latest.current;
    setAsking(true);
    setProblem("");
    try {
      const said = await api.post<{ access: Access }>(`/api/proxmox/firewall/${encodeURIComponent(cluster)}/check`, { ...JSON.parse(wanted), ...next });
      if (turn !== latest.current) return false;
      setAccess(said.access);
      // As the server writes them: 10.50.0.7/24 is the network 10.50.0.0/24.
      setDraft({ ...next, management: said.access.networks.filter((n) => n.named).map((n) => n.network) });
      return true;
    } catch (e) {
      if (turn === latest.current) setProblem(String((e as Error).message));
      return false;
    } finally {
      if (turn === latest.current) setAsking(false);
    }
  }
  useEffect(() => {
    void ask(none);
    return () => { latest.current++; };
  }, [cluster, wanted, version]);

  // The step opens below what was pressed: on a phone that is off the screen.
  useEffect(() => { if (first) document.querySelector(`[data-el="${CSS.escape(id)}"]`)?.scrollIntoView({ block: "start" }); }, [first, id]);

  const add = (network: string) => ask({ management: [...draft.management.filter((n) => n !== network), network], management_remove: draft.management_remove.filter((n) => n !== network) });
  async function addTyped() {
    const network = typed.trim();
    if (network && await add(network)) setTyped("");
  }
  const takeOut = (network: string) => ask({ ...draft, management_remove: [...draft.management_remove, network] });
  const undo = (network: string) => ask({ management: draft.management.filter((n) => n !== network), management_remove: draft.management_remove.filter((n) => n !== network) });

  // Who confirms, and for how long: the server says what is usual until the person chooses.
  const who = chosen ?? access?.confirm ?? "opstend";
  const [usual, least, most] = MINUTES[who];
  const minutes = typedMinutes ?? String(usual);
  const fits = /^\d+$/.test(minutes) && Number(minutes) >= least && Number(minutes) <= most;
  const wrongMinutes = !fits && t("Give between {least} and {most} minutes.", { least, most });
  const prepare = () => onPrepare(first ? { ...draft, confirm: who, deadline: Number(minutes) * 60 } : draft);

  const changed = draft.management.length + draft.management_remove.length > 0;
  const said = (n: Network) => [n.kind === "opstend" ? t("OpsTend and the Proxmox hosts themselves") : n.why, n.yours && t("you work from here")].filter(Boolean).join(" · ");
  const why = (o: Offer) => {
    if (!o.why) return [o.name, o.source && t("known from {source}", { source: o.source })].filter(Boolean).join(" · ");
    return o.seen ? t("{why}, last {time}. It has no access to the hosts.", { why: o.why, time: when(o.seen, lang) }) : t("{why}. It has no access to the hosts.", { why: o.why });
  };

  return (
    <Section id={id} name={t("Who keeps access")} data-testid="who-keeps-access"
      sub={first ? t("With the firewall on, only these networks reach SSH and the web interface of the hosts. Check the list before you turn it on.") : t("Only these networks reach SSH and the web interface of the hosts.")}>
      <div className="stack">
        {!access && !problem && <Text id={`${id}/loading`} name={t("Loading …")} quiet>{t("Loading …")}</Text>}
        {access && (
          <List id={`${id}/networks`} name={t("Networks that keep access")} items={access.networks} idOf={(n) => key(n.network)} nameOf={(n) => n.network} empty={t("OpsTend knows no network that people reach the hosts from.")}>
            {(n) => (
              <>
                <b className="mono">{n.network}</b>
                <span className="muted small">{said(n)}</span>
                {n.public && <State tone="warn">{t("on the internet")}</State>}
                {n.job && <Link id={`${id}/networks/${key(n.network)}/job`} name={t("Open the job")} to={`/jobs/${n.job}`} small look="plain" />}
                {draft.management.includes(n.network) && <Button id={`${id}/networks/${key(n.network)}/undo`} name={t("Do not add {network}", { network: n.network })} effect="draft" small disabled={asking && t("Loading …")} onPress={() => undo(n.network)}>{t("Do not add")}</Button>}
                {!first && n.listed && n.kind !== "opstend" && !draft.management.includes(n.network) && (
                  <Button id={`${id}/networks/${key(n.network)}/take-out`} name={t("Take out {network}", { network: n.network })} effect="draft" small disabled={asking && t("Loading …")} onPress={() => takeOut(n.network)}>{t("Take out")}</Button>
                )}
              </>
            )}
          </List>
        )}
        {draft.management_remove.length > 0 && (
          <List id={`${id}/leaving`} name={t("Loses access with this change")} items={draft.management_remove} idOf={key} nameOf={(n) => n} data-testid="access-leaving">
            {(n) => (
              <>
                <b className="mono">{n}</b>
                <State tone="warn">{t("is taken out")}</State>
                <Button id={`${id}/leaving/${key(n)}/undo`} name={t("Keep {network}", { network: n })} effect="draft" small disabled={asking && t("Loading …")} onPress={() => undo(n)}>{t("Keep")}</Button>
              </>
            )}
          </List>
        )}

        {node ? (
          <Text id={`${id}/node`} name={t("Networks of a node")}>
            <p>{access?.on === false ? t("The datacenter firewall is off, so this node's is not applied yet. Who keeps access is chosen when you turn on the datacenter's.") : t("A node takes its networks from the datacenter. Add one there first, then turn on the node's firewall.")}</p>
            {access?.on && onDatacenter && <Button id={`${id}/node/datacenter`} name={t("Go to the list of the datacenter")} effect="look" onPress={onDatacenter} />}
          </Text>
        ) : (
          <>
            {access && access.offers.length > 0 && (
              <details open={access.offers.some((o) => o.why !== "")}>
                <summary>{t("Networks without access")} ({access.offers.length})</summary>
                <List id={`${id}/offers`} name={t("Networks without access")} items={access.offers} idOf={(o) => key(o.network)} nameOf={(o) => `${o.name} ${o.network}`.trim()} data-testid="access-offers">
                  {(o) => (
                    <>
                      <b className="mono">{o.network}</b>
                      <span className="muted small">{why(o)}</span>
                      {o.isolated && <State tone="warn">{t("isolated network")}</State>}
                      <Button id={`${id}/offers/${key(o.network)}/add`} name={t("Add {network}", { network: o.network })} effect="draft" small disabled={asking && t("Loading …")} onPress={() => add(o.network)}>{t("Add")}</Button>
                    </>
                  )}
                </List>
              </details>
            )}
            <Text id={`${id}/dial-in`} name={t("Networks of a VPN")}>
              <p>{t("OpsTend does not know every network that is handed to people who dial in (remote access from a phone, a WireGuard server). If yours is not in the list and you want to reach the hosts from there, add it here.")}</p>
            </Text>
            <form className="row" style={{ alignItems: "end" }} onSubmit={(e) => { e.preventDefault(); void addTyped(); }}>
              <Field id={`${id}/typed`} name={t("Address or network")} share="value" value={typed} onChange={(text) => { setTyped(text); setProblem(""); }} placeholder="10.50.0.0/16" autoComplete="off" spellCheck={false} />
              <Button id={`${id}/add`} name={t("Add")} effect="draft" submit disabled={typed.trim() === "" && t("Type an address or a network first.")} busy={asking} onPress={addTyped} />
            </form>
          </>
        )}
        {problem && <div role="alert"><Text id={`${id}/problem`} name={t("That did not work")} value={problem}><p className="field-why bad">{problem}</p></Text></div>}

        {access && access.left_out.length > 0 && (
          <Text id={`${id}/left-out`} name={t("Public addresses")} data-testid="access-left-out">
            <p>{t("People also came from public addresses: {addresses}. They get no access to the hosts by themselves, because such an address can belong to somebody else tomorrow. OpsTend itself stays reachable under its public name. To give one access all the same, type it above.", { addresses: access.left_out.join(", ") })}</p>
          </Text>
        )}
        {access && !node && access.unheard.length > 0 && (
          <Text id={`${id}/unheard`} name={t("Not asked")} data-testid="access-unheard"><p>{t("No answer about who signed in to OpsTend on {nodes}. Whoever only used it there may be missing here.", { nodes: access.unheard.join(", ") })}</p></Text>
        )}
        {access && first && access.services.length > 0 && (
          <details>
            <summary>{t("What the hosts serve besides, and stays open")} ({access.services.length})</summary>
            <List id={`${id}/services`} name={t("What the hosts serve")} items={access.services} idOf={(s) => key(s.port)} nameOf={(s) => `${s.port} ${s.what}`.trim()} data-testid="access-services">
              {(s) => <><b className="mono">{s.port}</b><span>{s.what || t("unknown program")}</span><span className="muted small">{s.networks.length ? t("from {networks}", { networks: s.networks.join(", ") }) : t("from anywhere")}</span></>}
            </List>
          </details>
        )}
        {access && first && access.unread.length > 0 && <Text id={`${id}/unread`} name={t("Not read")}><p>{t("OpsTend could not read what {nodes} serves. Add rules for it yourself.", { nodes: access.unread.join(", ") })}</p></Text>}

        {access && first && (
          <>
            <Choice id={`${id}/confirm`} name={t("Who confirms that the firewall stays on")} look="list" value={who} onChange={(value) => { setChosen(value as Who); setMinutes(null); }}
              help={access.confirm_held || undefined}
              options={[
                { value: "person", name: t("I do"), help: t("OpsTend turns it on, checks, and then waits for you: open SSH and the web interface from where you work and press “I can get in”. Without that the host turns the firewall off again."), disabled: access.confirm_held !== "" },
                { value: "opstend", name: "OpsTend", help: t("After its own checks. They show that OpsTend still reaches the hosts, not that you do.") },
              ]} />
            <Field id={`${id}/minutes`} name={t("Minutes to confirm")} type="number" min={least} max={most} value={minutes} onChange={setMinutes} problem={wrongMinutes || undefined} />
          </>
        )}

        {(first || changed) && (
          <div className="row">
            <Button id={`${id}/preview`} name={t("Preview")} look="primary" effect="change" call="POST /api/proxmox/firewall/{}/jobs" busy={busy} disabled={(!access && t("Loading …")) || (typed.trim() !== "" && t("Add the network you typed, or clear the field.")) || (first && wrongMinutes)} onPress={prepare} />
            {first ? <Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={() => onCancel?.()} /> : <Button id={`${id}/discard`} name={t("Discard")} effect="draft" onPress={() => ask(none)} />}
          </div>
        )}
      </div>
    </Section>
  );
}
