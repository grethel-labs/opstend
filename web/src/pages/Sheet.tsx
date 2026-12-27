// "Your fleet on one sheet": the first overview, five questions with a drawing each, and the
// button for the tour (docs/design-look.md, section 9). Everything on it is real data.
import { useContext, useEffect, type ReactNode } from "react";
import { api, type Session } from "../api";
import { FirstSteps, StopOffering, useFirstSteps, type FirstStepsState } from "../components/FirstSteps";
import { startTour } from "../components/Tour";
import { Loading } from "../components/Loading";
import { Button, Link, List, Section, State, Text, type Tone, Waits } from "../elements";
import { go, OverviewContext, useData, useLang, useSession, useT, useTn } from "../lib";
import { Flow, Stations } from "../look/drawings";
import { areas } from "../look/nav";
import { behind } from "../jobs/way";
import { Fleet, troubles, type Overview, type Problem } from "./Operations";
import "./operations.css";

type Policy = {
  autonomy: Record<string, string>;
  kill_switch: boolean;
  window: { days: string[]; start: string; timezone: string };
  security_updates?: { timing: string };
};

export function Sheet() {
  const t = useT();
  const tn = useTn();
  const { session } = useSession();
  const data = useContext(OverviewContext) as Overview | null;
  const { data: first, reload, waiting: unread } = useFirstSteps();
  if (!data) return <Loading />;
  const c = data.counts;
  const problems = [...troubles(data)].sort((a, b) => urgency(a) - urgency(b)).map((p) => ({
    key: p.id, name: p.name, note: p.incident?.detail ?? (p.service?.detail || p.service?.description), state: standing(t, p),
  }));
  const more = problems.length - 4;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t("Your fleet on one sheet")}</h1>
          <p className="muted">{t("Five questions one has at the start, each answered with a drawing. Everything here is real and can be opened.")}</p>
        </div>
        <Button id="sheet/tour" name={t("Tour with Zorec")} look="primary" icon="play" effect="look" onPress={startTour} />
      </div>

      <Part number={1} id="what" question={t("What is all this?")}>
        <p>{[
          tn("Your fleet: {count} machine.", "Your fleet: {count} machines.", c.hosts),
          tn("It runs {count} VM or container.", "It runs {count} VMs and containers.", c.guests),
          t("Every box is a machine, every small box in it runs on it. OpsTend looks after all of them."),
        ].join(" ")}</p>
        <Fleet id="sheet/fleet" />
      </Part>

      <Part number={2} id="do" question={t("What do I have to do?")}>
        <p>{t("Only decide. OpsTend and Zorec propose changes; each waits as a yellow note until you look at it and approve it.")}</p>
        <Flow label={t("The way of a change: a proposal, your approval, the run, a check of the result")} stages={[
          { things: [{ key: "proposal", name: t("A proposal") }] },
          { things: [{ key: "approval", name: t("Your approval"), note: t("Only you can give it") }] },
          { things: [{ key: "run", name: t("It runs") }] },
          { things: [{ key: "check", name: t("The result is checked") }] },
        ]} />
        <List id="sheet/waits" name={t("Jobs that wait for you")} items={data.decisions} idOf={(j) => j.id} nameOf={(j) => j.title} empty={t("Nothing is waiting for you.")}>
          {(j) => (
            <div className="item ops-note">
              <Link id={`sheet/waits/${j.id}/open`} name={j.title} to={`/jobs/${j.id}`} />
              <Stations done={behind(j.state)} total={4} label={t("Way of the job")} />
            </div>
          )}
        </List>
        <Waits on={unread} />
        {first && first.done < first.total && <FirstSteps state={first} />}
      </Part>

      <Part number={3} id="self" question={t("What happens by itself?")}>
        <ByItself />
      </Part>

      <Part number={4} id="wrong" question={t("Is something wrong right now?")}>
        {problems.length === 0 ? <Text id="sheet/wrong/none" name={t("Is something wrong right now?")}><State tone="ok">{t("No. Everything runs.")}</State></Text> : (
          <>
            <div className="sheet-wrong">
              <Flow label={problems.map((p) => p.name).join(", ")} stages={[{ things: problems.slice(0, 4) }]} />
            </div>
            {more > 0 && <p className="muted small">{tn("{count} more thing is not in order.", "{count} more things are not in order.", more)}</p>}
            <Link id="sheet/wrong/open" name={t("All of them on Operations")} to="/" look="plain" />
          </>
        )}
      </Part>

      <Part number={5} id="where" question={t("Where do I find what?")}>
        <div className="sheet-beside sheet-where">
          <Flow label={t("The areas of the app")} stages={[{ things: areas(t, session.role === "admin").filter((a) => a.id in ABOUT).map((a) => (
            { key: a.id, name: a.name, note: t(ABOUT[a.id]), to: { id: `sheet/where/${a.id}`, path: a.path } }
          )) }]} />
        </div>
        <p className="muted small">{t("And you can ask Zorec anywhere.")}</p>
      </Part>

      <div className="row">
        <Button id="sheet/tour-again" name={t("Tour with Zorec")} look="primary" icon="play" effect="look" onPress={startTour} />
        <Link id="sheet/operations" name={t("To Operations")} to="/" look="plain" />
        {first && <StopOffering dismissed={first.dismissed} reload={reload} />}
      </div>
    </>
  );
}

/** Marks a text for the translation catalogs; it is translated where it is shown. */
const t_ = (text: string) => text;
const ABOUT: Record<string, string> = {
  operations: t_("what counts today"),
  systems: t_("the machines"),
  applications: t_("what runs on them"),
  network: t_("how everything is connected"),
  jobs: t_("every change, with its way"),
  security: t_("what could be attacked"),
  updates: t_("what has a newer version"),
  settings: t_("how OpsTend behaves"),
};

function Part({ number, id, question, children }: { number: number; id: string; question: string; children: ReactNode }) {
  return (
    <section className="sheet-part" aria-labelledby={`sheet-${id}`}>
      <div className="sheet-head"><span className="sheet-number" aria-hidden="true">{number}</span><h2 id={`sheet-${id}`}>{question}</h2></div>
      {children}
    </section>
  );
}

/** What needs a person comes first, what OpsTend already works on last. */
function urgency(p: Problem): number {
  if (!p.incident) return 1;
  return { needs_operator: 0, waiting: 2 }[p.incident.state] ?? 3;
}

function standing(t: (text: string) => string, p: Problem): { tone: Tone; word: string } {
  if (!p.incident) return { tone: "bad", word: t("Look at it") };
  if (p.incident.state === "needs_operator") return { tone: "bad", word: t("Needs you") };
  if (p.incident.state === "waiting") return { tone: "warn", word: t("Waiting") };
  return { tone: "info", word: t("Being fixed") };
}

/** What the rules let OpsTend do without asking. */
function ByItself() {
  const t = useT();
  const lang = useLang();
  const { data } = useData<Policy>("/api/policy", ["job", "tick"]);
  if (!data) return <Loading />;
  const names: Record<string, string> = {
    restart: t("Restarts"), reschedule: t("Moving to another machine"), address: t("Following a new address"), patch: t("Security updates"), upgrade: t("Upgrades"),
    quarantine: t("Quarantine"), network: t("Network changes"), hardening: t("Security fixes"), deploy: t("Installations"), backup: t("Backups"),
    power: t("Switching on and off"), sandbox: t("Sandboxes"), system: t("System services"), maintenance: t("Maintenance"), opstend: t("Updates of OpsTend"),
  };
  const sorted = (rule: string) => Object.entries(data.autonomy).filter(([, r]) => r === rule).map(([k]) => names[k] ?? k).join(", ");
  const days = data.window.days.map((d) => new Intl.DateTimeFormat(lang, { weekday: "short" }).format(new Date(2024, 0, 1 + ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].indexOf(d)))).join(", ");
  const when = `${days} ${data.window.start.slice(0, 5)} (${data.window.timezone})`;
  return (
    <Section id="sheet/self" name={t("What happens by itself?")} title={null}>
      {data.kill_switch && <p><State tone="warn">{t("Stopped: OpsTend does nothing on its own right now.")}</State></p>}
      <div className="sheet-beside">
        <Flow label={t("Maintenance window: {when}", { when })} stages={[{ things: [
          { key: "auto", name: t("On its own"), note: sorted("auto") || t("Nothing") },
          { key: "ask", name: t("It asks first"), note: sorted("propose") || t("Nothing") },
        ] }]} />
      </div>
      <p className="muted small">{t("Maintenance window: {when}", { when })}</p>
      <Link id="sheet/self/settings" name={t("Change these rules")} to="/settings?tab=automation" look="plain" small />
    </Section>
  );
}

/** Set while nobody is signed in. It outlives a new page load: the sign-in service sends
 * the person back to a fresh one. */
const CAME_IN = "opstend.came-in";

/** After signing in or setting up, a person who still has steps to do lands on the sheet. */
export function useLandOnSheet(session: Session | null) {
  useEffect(() => {
    if (!session) return;
    if (!session.user) {
      sessionStorage.setItem(CAME_IN, "1");
      return;
    }
    if (!sessionStorage.getItem(CAME_IN)) return;
    sessionStorage.removeItem(CAME_IN);
    const here = window.location.hash;
    // Signing in happens at the start page; setting up at the link of the installer.
    if (session.role !== "admin" || !(here === "" || here === "#/" || here.startsWith("#/setup"))) return;
    void api.get<FirstStepsState>("/api/first-steps").then((first) => {
      if (!first.dismissed && first.done < first.total) go("/sheet");
    }, () => undefined);
  }, [session]);
}
