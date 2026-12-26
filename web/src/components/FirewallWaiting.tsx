// The first enabling of a Proxmox firewall waits for a person (#713): until when, how to try
// SSH and the web interface, and the button that says "I can get in". Without it the host
// turns the firewall off by itself. How it ended stays here until this person said that they
// saw it (#751); the server keeps that, so it is there also for a page opened only afterwards.
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { Button, Link, List, Section, Text, type ActionResult, Waits } from "../elements";
import { useCan, useData, useLang, useT, useTn } from "../lib";
import { waitsId } from "./firewallWaits";

type Waiting = { job: string; cluster: string; ready: boolean; until: string; nodes: { name: string; address: string }[]; confirmed_by: string | null };

type Outcome = { job: string; cluster: string; node: string; how: "on" | "back" | "unknown"; reason: string; at: string; confirmed_by: string | null };

const host = (address: string) => (address.includes(":") ? `[${address}]` : address);

/** What waits and what ended, on top of the page. It asks for itself: the time runs on also while a Proxmox
 * system does not answer and the rest of the page has nothing to show. */
export function FirewallWaits() {
  const { data, reload, waiting: unanswered } = useData<Waiting[]>("/api/proxmox/firewall-waiting", ["tick", "job"]);
  return (
    <>
      <Waits on={unanswered} />
      {data?.map((w) => <FirewallWaiting key={w.job} waiting={w} onSaid={reload} />)}
      <FirewallOutcomes />
    </>
  );
}

function useHeadline() {
  const t = useT();
  return (how: Outcome["how"]) =>
    how === "on" ? t("The firewall stays on")
    : how === "back" ? t("The firewall was taken back")
    : t("Did the firewall stay on?");
}

function FirewallOutcomes() {
  const { data, reload, waiting: unanswered } = useData<Outcome[]>("/api/proxmox/firewall-outcomes", ["tick", "job"]);
  const headline = useHeadline();
  const entries = useRef(new Map<string, HTMLElement>());
  // The button goes with what was seen: the keyboard goes on to the next one, else to the page.
  const next = (job: string) => {
    const i = data?.findIndex((o) => o.job === job) ?? 0;
    const neighbour = data?.[i + 1] ?? data?.[i - 1];
    const other = neighbour && entries.current.get(neighbour.job)?.querySelector<HTMLElement>("button");
    const main = document.getElementById("main");
    if (!other) main?.setAttribute("tabindex", "-1");
    (other ?? main)?.focus();
    reload();
  };
  return (
    <>
      {/* There before the news arrives, so that a screen reader says it. */}
      <p className="sr-only" role="status" data-announces="">{data?.map((o) => `${o.cluster}: ${headline(o.how)}`).join(". ")}</p>
      <Waits on={unanswered} />
      {data?.length ? <div className="stack">{data.map((o) => <div key={o.job} ref={(el) => { if (el) entries.current.set(o.job, el); else entries.current.delete(o.job); }}><FirewallOutcome outcome={o} onSeen={() => next(o.job)} /></div>)}</div> : null}
    </>
  );
}

function FirewallOutcome({ outcome, onSeen }: { outcome: Outcome; onSeen: () => void }) {
  const t = useT();
  const lang = useLang();
  const headline = useHeadline();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const { cluster, node, how, reason } = outcome;
  const id = `pve-ended-${outcome.job}`;
  const when = `${node ? `${cluster} · ${node}` : cluster} · ${new Date(outcome.at).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}`;
  const what = how === "on" ? (outcome.confirmed_by ? t("{person} confirmed, and OpsTend still got in.", { person: outcome.confirmed_by }) : "")
    : how === "back" ? reason
    : t("OpsTend cannot say whether the firewall is still on. Look at the job. {reason}", { reason });

  async function seen(): Promise<ActionResult> {
    setBusy(true);
    setProblem("");
    try {
      await api.post(`/api/proxmox/firewall/${encodeURIComponent(cluster)}/jobs/${encodeURIComponent(outcome.job)}/seen`, {});
      onSeen();
      return { ok: true };
    } catch (e) {
      const said = String((e as Error).message);
      setProblem(said);
      return { ok: false, reason: said };
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section id={id} name={headline(how)} data-testid="firewall-ended">
      <div className="stack">
        <Text id={`${id}/when`} name={t("Where and when")} value={when}><p className="muted">{when}</p></Text>
        {what && <Text id={`${id}/what`} name={t("What happened")} value={what}><p className={how === "on" ? undefined : "field-why bad"}>{what}</p></Text>}
        {problem && <div role="alert"><Text id={`${id}/problem`} name={t("That did not work")} value={problem}><p className="field-why bad">{problem}</p></Text></div>}
        <div className="row">
          <Button id={`${id}/seen`} name={t("I have seen this")} effect="change" by="person" call="POST /api/proxmox/firewall/{}/jobs/{}/seen" busy={busy} onPress={seen} />
          <Link id={`${id}/job`} name={t("Open the job")} look="plain" to={`/jobs/${outcome.job}`} />
        </div>
      </div>
    </Section>
  );
}

function FirewallWaiting({ waiting, onSaid }: { waiting: Waiting; onSaid: () => void }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const canAct = useCan("operator");
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 5000);
    return () => clearInterval(timer);
  }, []);

  const { cluster } = waiting;
  const id = waitsId(cluster);
  const end = new Date(waiting.until);
  const left = Math.max(0, Math.ceil((end.getTime() - now) / 60_000));
  const time = end.toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });
  const over = end.getTime() <= now;

  async function confirm(): Promise<ActionResult> {
    setBusy(true);
    setProblem("");
    try {
      await api.post(`/api/proxmox/firewall/${encodeURIComponent(cluster)}/jobs/${encodeURIComponent(waiting.job)}/confirm`, {});
      onSaid();
      return { ok: true, job: waiting.job };
    } catch (e) {
      const reason = String((e as Error).message);
      setProblem(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }

  const said = waiting.confirmed_by !== null;
  const what = said ? t("{person} confirmed. OpsTend checks once more. If it still gets in as well, the firewall stays on.", { person: waiting.confirmed_by })
    : over ? t("The time is over. The host turns the firewall off again by itself.")
    : waiting.ready ? t("The firewall is on. Open SSH and the web interface from where you work. Do you get in? Then say so here. Otherwise do nothing: the host turns the firewall off again by itself.")
    : t("The firewall is coming on, and OpsTend checks for about two minutes that everything is still reached. After that it waits for you here.");
  const not = !canAct ? t("Your role may only look.") : over ? t("The time is over.") : !waiting.ready ? t("OpsTend is still checking.") : false;
  return (
    <Section id={id} name={said || over ? t("Firewall") : t("The firewall waits for you")} data-testid="firewall-waiting">
      <div className="stack">
        <Text id={`${id}/what`} name={t("What to do")} value={what}><p>{what}</p></Text>
        {!said && !over && (
          <Text id={`${id}/until`} name={t("Until when")} data-testid="waiting-until">
            <b>{tn("Until {time}, {count} minute left", "Until {time}, {count} minutes left", left, { time, count: left })}</b>
          </Text>
        )}
        {!said && !over && (
          <List id={`${id}/nodes`} name={t("Try it on each host")} items={waiting.nodes.filter((n) => n.address)} idOf={(n) => n.name} nameOf={(n) => n.name}>
            {(n) => (
              <>
                <b>{n.name}</b>
                <Link id={`${id}/nodes/${n.name}/web`} name={t("Web interface of {name}", { name: n.name })} href={`https://${host(n.address)}:8006`}>{t("Web interface")}</Link>
                <Link id={`${id}/nodes/${n.name}/ssh`} name={t("SSH to {name}", { name: n.name })} href={`ssh://root@${host(n.address)}`}><span className="mono">ssh root@{n.address}</span></Link>
              </>
            )}
          </List>
        )}
        {problem && <div role="alert"><Text id={`${id}/problem`} name={t("That did not work")} value={problem}><p className="field-why bad">{problem}</p></Text></div>}
        <div className="row">
          {!said && <Button id={`${id}/confirm`} name={t("I can get in")} look="primary" icon="check" effect="change" by="person" call="POST /api/proxmox/firewall/{}/jobs/{}/confirm" busy={busy} disabled={not} onPress={confirm} />}
          <Link id={`${id}/job`} name={t("Open the job")} look="plain" to={`/jobs/${waiting.job}`} />
        </div>
      </div>
    </Section>
  );
}
