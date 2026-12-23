// The first enabling of a Proxmox firewall waits for a person (#713): until when, how to try
// SSH and the web interface, and the button that says "I can get in". Without it the host
// turns the firewall off by itself.
import { useEffect, useState } from "react";
import { api } from "../api";
import { Button, Link, List, Section, Text, type ActionResult } from "../elements";
import { useCan, useData, useLang, useT, useTn } from "../lib";
import { waitsId } from "./firewallWaits";

type Waiting = { job: string; cluster: string; ready: boolean; until: string; nodes: { name: string; address: string }[]; confirmed_by: string | null };

const host = (address: string) => (address.includes(":") ? `[${address}]` : address);

/** What waits, on top of the page. It asks for itself: the time runs on also while a Proxmox
 * system does not answer and the rest of the page has nothing to show. */
export function FirewallWaits() {
  const { data, reload } = useData<Waiting[]>("/api/proxmox/firewall-waiting", ["tick", "job"]);
  return <>{data?.map((w) => <FirewallWaiting key={w.job} waiting={w} onSaid={reload} />)}</>;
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
