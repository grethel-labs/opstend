import { useEffect, useState } from "react";
import { api } from "../api";
import { Button, Link, Section, Text, Waits, type ActionResult } from "../elements";
import { useCan, useData, useLang, useT, when } from "../lib";
import "./diagnosis.css";

type Certainty = "sure" | "likely" | "open";
type Cause = { kind: string; certainty: Certainty; text: string; next_step: string; evidence: string[] };
type Fact = { id: string; text: string; at?: string; href?: string };
type Found = {
  summary: string; causes: Cause[]; facts: Fact[]; not_checked: string[];
  log_lines?: Record<string, string>; log_lines_note?: string; lines_available?: boolean;
};

/** Why a job failed or what is wrong with an application, as OpsTend finds it without a
 * language model. `live`: a path that also asks the machine; the stored answer stands
 * until it has answered. */
/** Causes whose next step is taken on the machine. */
const ON_THE_MACHINE = ["disk_full", "out_of_memory", "file_watchers", "name_resolution", "unreachable", "host_silent", "port_in_use"];

/** How long the page below waits for the live look; after that the stored answer stays
 * until the person asks for the newer one. */
const PATIENCE_MS = 2000;

/** What the person reads as the finding; the rest may change without a word. */
const finding = (f: Found) => JSON.stringify([f.summary, f.causes.map((c) => [c.kind, c.certainty, c.text, c.next_step])]);

export function Diagnosis({ id, title, path, live, lines, there, host }: {
  id: string; title: string; path: string; live?: string; lines?: string;
  /** The page of the machine it runs on, where the page knows it. */
  host?: string;
  /** Where the next step is taken, when that is another page. */
  there?: { to: string; name: string };
}) {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const stored = useData<Found>(path);
  // Asked once: every event would otherwise ask the machine again.
  const now = useData<Found>(live ?? null, []);
  const [read, setRead] = useState<Found | null>(null);
  const [late, setLate] = useState(false);
  const [taken, setTaken] = useState(false);
  useEffect(() => {
    if (!live) return;
    const patience = setTimeout(() => setLate(true), PATIENCE_MS);
    return () => clearTimeout(patience);
  }, [live]);
  useEffect(() => { if (now.data && !late) setTaken(true); }, [now.data, late]);
  const inTime = taken || !late ? now.data : null;
  const held = !read && !inTime && stored.data ? now.data : null; // answered too late to just appear
  const newer = held && finding(held) !== finding(stored.data as Found);
  // The same finding: what stands in the closed lists is taken over, which moves nothing.
  const quiet = held && !newer && stored.data && held.causes.every((c) => c.certainty !== "open")
    ? { ...stored.data, causes: held.causes, facts: held.facts } : null;
  const found = read ?? inTime ?? quiet ?? stored.data;
  // What stands below is drawn when this is there, so nothing moves under a finger.
  if (!found) return <Waits on={!stored.error} />;
  const facts = new Map(found.facts.map((f) => [f.id, f]));
  // How well the cause is shown, not whether things are well: no colour, no tick.
  const words: Record<Certainty, string> = { sure: t("Cause certain"), likely: t("Cause likely"), open: t("Cause open") };
  const machine = found.facts.find((f) => f.href?.startsWith("#/object/"))?.href?.slice(1) ?? host;
  // A job named by a fact, other than the one the page shows.
  const earlier = found.facts.map((f) => f.href?.slice(1)).find((to) => to?.startsWith("/jobs/") && !path.endsWith(to));
  const job = earlier ? { to: earlier, name: t("Open the job") } : undefined;
  const target = (c: Cause) => (machine && ON_THE_MACHINE.includes(c.kind) ? { to: machine, name: t("Open the host") } : there ?? job);
  const mayRead = (f: Found) => Boolean(lines && isAdmin && f.lines_available && !f.log_lines);
  const canRead = mayRead(found);
  // Lines that only the late answer knows of are offered in the line kept free for it.
  const lateLines = Boolean(held && !newer && !canRead && mayRead(held));
  const linesButton = <Button id={`${id}/lines`} name={t("Show log lines")} small effect="look" onPress={showLines} />;
  // Where nothing explains it, the person is still not left alone.
  const otherwise = canRead ? { text: t("Look at the log lines"), link: undefined }
    : job ? { text: t("Look at what happened in that job"), link: job }
      : { text: t("Ask Zorec"), link: undefined };
  const fact = (f: Fact) => (
    <li key={f.id}>
      {f.href ? <Link id={`${id}/fact/${f.id}`} name={f.text} to={f.href.replace(/^#/, "")} /> : f.text}
      {f.at && <span className="muted small"> · {when(f.at, lang)}</span>}
    </li>
  );
  async function showLines(): Promise<ActionResult> {
    try {
      setRead(await api.get<Found>(lines as string));
      return { ok: true };
    } catch (e) {
      return { ok: false, reason: String((e as Error).message) };
    }
  }
  const used = new Set(found.causes.flatMap((c) => c.evidence));
  const rest = found.facts.filter((f) => !used.has(f.id));
  const section = (
    <Section id={id} name={title} data-testid="diagnosis">
      {live && (
        <div role="status" className="diagnosis-status muted small">
          {!now.data && !now.error ? t("Asking the host …")
            : newer ? <Button id={`${id}/newer`} name={t("New finding, show it")} small effect="look" onPress={() => { setTaken(true); }} />
              : lateLines ? linesButton : " "}
        </div>
      )}
      {found.causes.length === 0 && (
        <>
          <Text id={`${id}/summary`} name={title}>{found.summary}</Text>
          <div className="diagnosis-next">
            <div><b>{t("Next step")}:</b> {otherwise.text}</div>
            {otherwise.link && <Link id={`${id}/next`} name={otherwise.link.name} to={otherwise.link.to} look="plain" small />}
          </div>
        </>
      )}
      {found.causes.map((c) => (
        <div key={c.kind} className="diagnosis-cause">
          <div className="row between wrap">
            <Text id={`${id}/cause/${c.kind}`} name={t("Cause")}><b>{c.text}</b></Text>
            <span className="diagnosis-certainty small muted">{words[c.certainty]}</span>
          </div>
          <div className="diagnosis-next">
            <div><b>{t("Next step")}:</b> {c.next_step}</div>
            {target(c) && <Link id={`${id}/there/${c.kind}`} name={target(c)!.name} to={target(c)!.to} look="plain" small />}
          </div>
          <details open={c.certainty === "open"}>
            <summary className="small">{t("What it rests on")}</summary>
            <ul className="small">{c.evidence.map((x) => facts.get(x)).filter((x): x is Fact => Boolean(x)).map(fact)}</ul>
          </details>
        </div>
      ))}
      {rest.length > 0 && (
        <details>
          <summary className="small">{t("What else was seen")}</summary>
          <ul className="small">{rest.map(fact)}</ul>
        </details>
      )}
      {canRead && (
        <div className="row">{linesButton}</div>
      )}
      {found.log_lines_note && <div className="banner warn small">{found.log_lines_note}</div>}
      {Object.entries(found.log_lines ?? {}).map(([unit, text]) => (
        <div key={unit} className="diagnosis-log">
          <div className="small mono">{unit}</div>
          <pre className="cmdout" aria-label={t("Last log lines")} tabIndex={0}>{text}</pre>
        </div>
      ))}
      {found.not_checked.length > 0 && (
        <div className="muted small diagnosis-unseen">
          <h3>{t("Not looked at")}</h3>
          <ul>{found.not_checked.map((x) => <li key={x}>{x}</li>)}</ul>
        </div>
      )}
    </Section>
  );
  return (
    <>
      {section}
      <Waits on={Boolean(live) && !now.data && !now.error && !late} />
    </>
  );
}
