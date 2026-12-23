import { useState } from "react";
import { api } from "../api";
import { Pill } from "./ui";
import { Button, Link, List, Section, State, type ActionResult } from "../elements";
import { Flow } from "../look/drawings";
import { useConfirm } from "../shop/Confirm";
import { ReviewAgain, type CancelledReview } from "./ReviewAgain";
import type { UpdateOptions } from "../shop/types";
import { UpdateRuleForm } from "../shop/UpdateRuleForm";
import { useData, useT, useLang, when } from "../lib";
import { blocks, type Alert, type Inline, type Line, type Mark } from "./releaseText";

export type { Mark } from "./releaseText";
/** One release between the running and the offered version. Its text is written by others:
 * a small, safe part of its Markdown is shown as structure (releaseText.ts), never as HTML. */
export type ReleaseNote = { tag: string; name: string; published: string; url: string; cut: boolean; lines: Line[] };
export type Notes = { source: string; via: string; problem: string; releases: ReleaseNote[]; more: number; marks: Mark[]; fixes: string[] };
/** A security advisory the running version is in. */
export type Advisory = {
  id: string; cve: string | null; summary: string; severity: string; url: string; fixed: string | null;
  service: string; version: string; fixed_by: string | null; kev: boolean;
};
export type VersionItem = {
  service: string; current: string; candidate: string; kind: "rebuild" | "patch" | "minor" | "major";
  failed: Failed | null; notes?: Notes | null;
};
/** `no_trial`: no trial on a copy was possible (its downloads do not fit beside it); a person may update without one. */
type Failed = { reason: string; at: string; no_trial?: boolean };
/** A newer version of the application's adapter: what it changes, in plain words. */
export type AdapterOffer = {
  current: string | null; version: string; images: Record<string, string>; changes: string[];
  asks: boolean; fixes_only: boolean; blocked: string; failed: Failed | null;
};
export type Versions = {
  workload: string; name: string; policy: "autonomous" | "automatic" | "ask" | "off"; options?: UpdateOptions; review?: string | null; cancelled?: CancelledReview[]; review_note?: string; checked_at: string | null; error: string; items: VersionItem[]; adapter: AdapterOffer | null;
  advisories?: Advisory[]; advisory_problems?: { service: string; text: string }[];
};

type Act = (action: string, extra?: Record<string, unknown>) => Promise<ActionResult>;

/** Only addresses on the web: whatever an answer says, a link never runs anything. */
const external = (url: string) => (url.startsWith("https://") ? url : undefined);

/** The version of an image: its tag, also when it is pinned by digest (name:1.2@sha256:…). */
const tag = (image: string) => {
  const name = image.split("@")[0];
  return name.slice(name.lastIndexOf(":") + 1);
};

/** The first number of a version tag ("v2.3.1" → 2), or null. */
const major = (version: string) => {
  const m = /^v?(\d+)/.exec(version);
  return m ? Number(m[1]) : null;
};

/** A version offered only for a person to choose that keeps the major number: newer than
 * the adapter lets in by itself, not a new major version. */
const beyondLevel = (i: VersionItem) => i.kind === "major" && major(tag(i.current)) === major(tag(i.candidate));

function useKinds() {
  const t = useT();
  return { rebuild: t("Rebuilt (fixes)"), patch: t("Fix release"), minor: t("Newer version"), major: t("New major version") };
}

/** What applies where the server sends no options. One object: the form takes a new one for a new value. */
const NO_OPTIONS = { majors: false, wider_rights: false };

/** "web 2.1 → 2.3" for one offered update. `drawn`: the drawing above it already says what
 * kind of step it is. */
function VersionLine({ item, drawn }: { item: VersionItem; drawn?: boolean }) {
  const t = useT();
  const kinds = useKinds();
  return (
    <span><b>{item.service}</b> <span className="mono">{item.kind === "rebuild" ? t("{version}, new image", { version: tag(item.current) }) : `${tag(item.current)} → ${tag(item.candidate)}`}</span> {!drawn && <span className="muted">· {beyondLevel(item) ? kinds.minor : kinds[item.kind]}</span>}{(item.notes?.fixes.length ?? 0) > 0 && <> <Pill state="high">{t("Fixes a security advisory")}</Pill></>}</span>
  );
}

/** Newer versions of one application, how they are installed, and updating now. */
export function AppVersions({ workload, canAct, onAction }: { workload: string; canAct: boolean; onAction: Act }) {
  const t = useT();
  const lang = useLang();
  const { data, reload } = useData<Versions>(`/api/workloads/${workload}/updates`, ["job", "workload", "update_review", "tick", "incidents", "event"]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const confirm = useConfirm(`versions/${workload}/confirm`);
  const kinds = useKinds();
  if (!data) return null;
  const base = `apps/${workload}/versions`;
  const version = (i: VersionItem) => (i.kind === "rebuild" ? t("{version}, new image", { version: tag(i.current) }) : `${tag(i.current)} → ${tag(i.candidate)}`);

  async function run(call: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await call();
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }
  // Everything that is not a major version installs together.
  const together = data.items.filter((i) => i.kind !== "major" && !i.failed);
  const single = data.items.filter((i) => i.kind === "major" || i.failed);
  const update = (items: VersionItem[], untried = false) => onAction("update", { images: Object.fromEntries(items.map((i) => [i.service, i.candidate])), ...(untried ? { allow_without_trial: true } : {}) });

  const lookNow = () => confirm.ask({
    title: t("Look now?"), say: t("OpsTend asks the sources for new versions. Nothing is installed."), yes: t("Look for new versions"),
    run: () => run(() => api.post(`/api/workloads/${workload}/check-updates`, {})),
  });
  /** The way from what runs to what is offered. */
  const way = (i: VersionItem) => (
    <Flow label={`${i.service}: ${version(i)}`} stages={[
      { things: [{ key: "runs", name: tag(i.current), note: t("Running") }] },
      { by: beyondLevel(i) ? kinds.minor : kinds[i.kind], things: [{ key: "offered", name: i.kind === "rebuild" ? t("New image") : tag(i.candidate), note: i.service }] },
    ]} />
  );
  return (
    <Section id={base} name={t("Versions")} data-testid="app-versions" sub={t("A new version first has to work on a copy of your data. If it fails afterwards, data and version go back.")}
      action={canAct && <Button id={`${base}/look`} name={busy ? t("Looking …") : t("Look for new versions")} icon="refresh" small effect="change" disabled={busy && t("Looking …")} onPress={lookNow} />}>
      {canAct && (
        <UpdateRuleForm id={`versions/${workload}/rule`} rule={data.policy} options={data.options ?? NO_OPTIONS} disabled={busy} note={data.review_note}
          onSave={async (updates, options) => { await api.put(`/api/workloads/${workload}/update-policy`, { updates, options }); reload(); }} />
      )}
      {data.review && <p className="small"><Link id={`${base}/report`} name={t("Zorec's report")} to={`/apps/${encodeURIComponent(workload)}/updates/${encodeURIComponent(data.review)}`} /></p>}
      {data.cancelled?.map((c) => <ReviewAgain key={c.review} workload={workload} cancelled={c} canAct={canAct} onStarted={reload} />)}
      {error && <div className="banner warn small">{error}</div>}
      {data.error && <div className="banner warn small">{t("Not every version could be looked up: {error}", { error: data.error })}</div>}
      <Advisories data={data} base={base} />
      {data.adapter && <AdapterUpdate base={base} offer={data.adapter} canAct={canAct} onUpdate={(untried) => onAction("update", { adapter: data.adapter?.version, ...(untried ? { allow_without_trial: true } : {}) })} />}
      {data.items.length === 0 && !data.adapter && <p className="muted">{data.checked_at ? t("Up to date, checked {when}.", { when: when(data.checked_at, lang) }) : t("Not checked yet.")}</p>}
      {together.length > 0 && (
        <div className="app-offer small">
          {together.map((i) => <div key={i.service + i.candidate}>{way(i)}<VersionLine item={i} drawn /><ReleaseNotes notes={i.notes} base={`${base}/${i.service}`} /></div>)}
          {canAct && <div><Button id={`${base}/update`} name={t("Update")} look="primary" small effect="change" onPress={() => update(together)} /></div>}
        </div>
      )}
      {single.map((i) => (
        <div key={i.service + i.candidate} className="app-offer small">
          {way(i)}
          <div className="row between"><VersionLine item={i} drawn />{i.failed && (i.failed.no_trial ? <State tone="warn">{t("No trial possible")}</State> : <State tone="bad">{t("Did not work")}</State>)}</div>
          {i.failed && <span>{i.failed.reason}</span>}
          {i.kind === "major" && !i.failed && <span className="muted">{beyondLevel(i) ? t("This application installs only fix releases by itself. Read the release notes first.") : t("Major versions often change how data is stored. Read the release notes first.")}</span>}
          <ReleaseNotes notes={i.notes} base={`${base}/${i.service}`} />
          {i.failed?.no_trial && <WithoutTrial />}
          {canAct && <div className="row"><Button id={`${base}/${i.service}/update`} name={i.failed ? t("Try again") : t("Update")} small effect="change" onPress={() => update([i])} />
            {i.failed?.no_trial && <Button id={`${base}/${i.service}/untried`} name={t("Update without a trial")} small effect="change" onPress={() => update([i], true)} />}</div>}
        </div>
      ))}
      {confirm.dialog}
    </Section>
  );
}

function useMarks(): Record<Mark, string> {
  const t = useT();
  return { breaking: t("Breaking change"), migration: t("Migration"), security: t("Security") };
}

/** Text, code spans and links of one line. A link goes to https only and shows where it
 * leads: its address on hover, and its host after the text when the text is not the address. */
function Inlines({ parts }: { parts: Inline[] }) {
  return (
    <>
      {parts.map((p, k) => {
        if (p.kind === "code") return <code key={k}>{p.text}</code>;
        if (p.kind === "text") return <span key={k}>{p.text}</span>;
        return (
          <span key={k}>
            {/* A link inside text others wrote is no control of this page: not in the index, so Zorec cannot open it.
                Not a Link without an id: that takes no title, the address shown on hover, and only Copy.tsx and ui.tsx may leave out the id. */}
            {/* oxlint-disable-next-line react/forbid-elements */}
            <a href={p.href} title={p.href} target="_blank" rel="noopener noreferrer">{p.text}</a>
            {p.text !== p.href && <span className="muted link-host"> ({p.host})</span>}
          </span>
        );
      })}
    </>
  );
}

function Marks({ marks, labels }: { marks: Mark[]; labels: Record<Mark, string> }) {
  return <>{marks.map((m) => <span key={m} className={`mark ${m}`}>{labels[m]}</span>)}</>;
}

const marked = (marks: Mark[], base?: string) => [base, marks.length ? "marked" : undefined].filter(Boolean).join(" ") || undefined;

/** The text of one release: headings, list items, quotes and GitHub's alerts, code spans and
 * links as React elements; everything else as plain text. Lines keep their marks. */
function ReleaseText({ lines, labels }: { lines: Line[]; labels: Record<Mark, string> }) {
  const t = useT();
  const alerts: Record<Alert, string> = { note: t("Note"), tip: t("Tip"), important: t("Important"), warning: t("Warning"), caution: t("Caution") };
  return (
    <div className="release-text" data-testid="release-text">
      {blocks(lines).map((b, k) => {
        if (b.kind === "blank") return <div key={k} className="gap" />;
        if (b.kind === "heading") return <div key={k} className={marked(b.marks, "heading")}><Marks marks={b.marks} labels={labels} /><b><Inlines parts={b.inline} /></b></div>;
        if (b.kind === "text") return <div key={k} className={marked(b.marks)}><Marks marks={b.marks} labels={labels} /><Inlines parts={b.inline} /></div>;
        if (b.kind === "list") return (
          <ul key={k}>
            {b.items.map((i, j) => (
              <li key={j} className={marked(i.marks)} style={i.depth ? { marginLeft: `${i.depth * 1.2}em` } : undefined}>
                <Marks marks={i.marks} labels={labels} /><Inlines parts={i.inline} />
              </li>
            ))}
          </ul>
        );
        return (
          <blockquote key={k} className={b.alert ? `alert ${b.alert}` : undefined}>
            {b.alert && <b className="alert-label">{alerts[b.alert]}</b>}
            {b.lines.map((l, j) => <div key={j} className={marked(l.marks)}><Marks marks={l.marks} labels={labels} /><Inlines parts={l.inline} /></div>)}
          </blockquote>
        );
      })}
    </div>
  );
}

/** What changed between the running and the offered version, collapsed: the releases of the
 * application's source repository, with the lines that mention breaking changes, migrations
 * or security marked. Never rendered as HTML. */
function ReleaseNotes({ notes, base }: { notes?: Notes | null; base: string }) {
  const t = useT();
  const lang = useLang();
  const labels = useMarks();
  if (!notes) return null;
  if (notes.releases.length === 0) return notes.problem ? <span className="muted" data-testid="release-notes-missing">{notes.problem}</span> : null;
  return (
    <details className="release-notes" data-testid="release-notes">
      <summary>
        {t("Release notes")} <span className="muted">({notes.releases.length})</span>
        {notes.marks.map((m) => <span key={m}> <Pill state={m === "security" ? "high" : "warning"}>{labels[m]}</Pill></span>)}
      </summary>
      {notes.via === "atom" && <span className="muted">{t("Only the newest releases are listed: GitHub's limit for questions from this address was used up.")}</span>}
      {notes.releases.map((r) => (
        <div key={r.tag} className="release">
          <div className="row between">
            <b>{r.name || r.tag}</b>
            {external(r.url) && <Link id={`${base}/release-${r.tag}`} name={r.url.startsWith("https://github.com/") ? t("On GitHub") : t("Read at the source")} href={r.url} small look="plain" />}
          </div>
          {r.published && <span className="muted">{when(r.published, lang)}</span>}
          <ReleaseText lines={r.lines} labels={labels} />
          {r.cut && <span className="muted">{t("Shortened. Read all of it at the source.")}</span>}
        </div>
      ))}
      <div className="release-foot">
        {notes.more > 0 && <span className="muted">{t("Releases in between that are not shown: {count}.", { count: notes.more })}</span>}
        {notes.problem && <span className="muted">{notes.problem}</span>}
        {external(notes.source) && <Link id={`${base}/source`} name={t("Source repository")} href={notes.source} small look="plain" />}
      </div>
    </details>
  );
}

/** Security advisories the running version is in, and which offered version fixes each. */
function Advisories({ data, base }: { data: Versions; base: string }) {
  const t = useT();
  const found = data.advisories ?? [];
  const problems = data.advisory_problems ?? [];
  if (found.length === 0 && problems.length === 0) return null;
  return (
    <div className="app-offer small" data-testid="advisories">
      {found.length > 0 && <b>{t("Security advisories")}</b>}
      {found.map((a) => (
        <div key={a.service + a.id} className={`advisory sev-stripe ${a.severity}`}>
          <div className="row between">
            <span>{t("{service} {version} is affected by {advisory}.", { service: a.service, version: a.version, advisory: a.cve ?? a.id })}</span>
            <Pill state={a.severity} />
          </div>
          {a.summary && <span>{a.summary}</span>}
          <span className="muted">{a.fixed_by ? t("The offered version {version} fixes it.", { version: tag(a.fixed_by) }) : a.fixed ? t("Fixed in {version}.", { version: a.fixed }) : t("No version with a fix is known yet.")}</span>
          {a.kev && <span><Pill state="critical">{t("Known to be exploited")}</Pill></span>}
          {external(a.url) && <Link id={`${base}/advisory-${a.service}-${a.id}`} name={t("Read the advisory")} href={a.url} small look="plain" />}
        </div>
      ))}
      {problems.map((p) => <span key={p.service} className="muted">{p.text}</span>)}
    </div>
  );
}

/** Why an update can go without its trial on a copy, and what still protects it. */
function WithoutTrial() {
  const t = useT();
  return <span className="banner warn small">{t("No trial on a copy was possible: the application's downloads do not fit on its host a second time. You can update without the trial. A backup is made right before and is the way back; only a person signed in to OpsTend can approve it.")}</span>;
}

/** A newer version of the application's adapter, with what it changes and updating to it. */
function AdapterUpdate({ base, offer, canAct, onUpdate }: { base: string; offer: AdapterOffer; canAct: boolean; onUpdate: (untried: boolean) => Promise<ActionResult> }) {
  const t = useT();
  return (
    <div className="app-offer small" data-testid="adapter-update">
      <div className="row between"><b>{t("Adapter {before} → {after}", { before: offer.current ?? "–", after: offer.version })}</b>{offer.failed && (offer.failed.no_trial ? <Pill state="warning">{t("No trial possible")}</Pill> : <Pill state="failed">{t("Did not work")}</Pill>)}</div>
      <span className="muted">{t("A newer version of the description OpsTend runs this application from. It is built again from it; settings, secrets and data stay.")}</span>
      {offer.changes.length > 0 ? <ul className="small">{offer.changes.map((c) => <li key={c}>{c}</li>)}</ul> : <span>{t("Nothing changes that runs.")}</span>}
      {offer.asks && !offer.blocked && <span className="muted">{t("It may reach more than before, so it never installs by itself.")}</span>}
      {offer.failed && <span>{offer.failed.reason}</span>}
      {offer.blocked && <div className="banner warn small">{offer.blocked}</div>}
      {offer.failed?.no_trial && !offer.blocked && <WithoutTrial />}
      {canAct && !offer.blocked && <div className="row"><Button id={`${base}/adapter/update`} name={offer.failed ? t("Try again") : t("Update")} look="primary" small effect="change" onPress={() => onUpdate(false)} />
        {offer.failed?.no_trial && <Button id={`${base}/adapter/untried`} name={t("Update without a trial")} small effect="change" onPress={() => onUpdate(true)} />}</div>}
    </div>
  );
}

/** Newer application versions across the fleet, for the Updates page. */
export function AllAppVersions() {
  const t = useT();
  const { data } = useData<Versions[]>("/api/app-updates");
  if (!data || data.length === 0) return null;
  return (
    <Section id="app-updates" name={t("Applications")} flush>
      <List id="app-updates/list" name={t("Applications")} items={data} idOf={(a) => a.workload} nameOf={(a) => a.name}>
        {(a) => (
          <Link id={`app-updates/list/${a.workload}/open`} name={a.name} to={`/apps/${a.workload}`}>
            <span className="app-line small">
              <span className="row between"><b>{a.name}</b>{(a.items.some((i) => i.failed) || a.adapter?.failed) && <State tone="bad">{t("Did not work")}</State>}</span>
              {a.adapter && <span>{t("Adapter {before} → {after}", { before: a.adapter.current ?? "–", after: a.adapter.version })}</span>}
              {a.items.map((i) => <VersionLine key={i.service + i.candidate} item={i} />)}
            </span>
          </Link>
        )}
      </List>
    </Section>
  );
}
