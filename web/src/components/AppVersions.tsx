import { useState } from "react";
import { api } from "../api";
import { Card, Empty, Pill } from "./ui";
import { Icon } from "./Icon";
import { href, useData, useT, useLang, when } from "../lib";

/** What a line of release notes mentions, by fixed keyword rules (workloads/upstream.py). */
export type Mark = "breaking" | "migration" | "security";
/** One release between the running and the offered version. Its text is written by others:
 * it is only ever shown as plain text. */
export type ReleaseNote = { tag: string; name: string; published: string; url: string; cut: boolean; lines: { text: string; marks: Mark[] }[] };
export type Notes = { source: string; via: string; problem: string; releases: ReleaseNote[]; more: number; marks: Mark[]; fixes: string[] };
/** A security advisory the running version is in. */
export type Advisory = {
  id: string; cve: string | null; summary: string; severity: string; url: string; fixed: string | null;
  service: string; version: string; fixed_by: string | null; kev: boolean;
};
export type VersionItem = {
  service: string; current: string; candidate: string; kind: "rebuild" | "patch" | "minor" | "major";
  failed: { reason: string; at: string } | null; notes?: Notes | null;
};
/** A newer version of the application's adapter: what it changes, in plain words. */
export type AdapterOffer = {
  current: string | null; version: string; images: Record<string, string>; changes: string[];
  asks: boolean; fixes_only: boolean; blocked: string; failed: { reason: string; at: string } | null;
};
export type Versions = {
  workload: string; name: string; policy: "automatic" | "ask" | "off"; checked_at: string | null; error: string; items: VersionItem[]; adapter: AdapterOffer | null;
  advisories?: Advisory[]; advisory_problems?: { service: string; text: string }[];
};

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

export function useKinds() {
  const t = useT();
  return { rebuild: t("Rebuilt (fixes)"), patch: t("Fix release"), minor: t("Newer version"), major: t("New major version") };
}

/** "web 2.1 → 2.3" for one offered update. */
export function VersionLine({ item }: { item: VersionItem }) {
  const t = useT();
  const kinds = useKinds();
  return (
    <span><b>{item.service}</b> <span className="mono">{item.kind === "rebuild" ? t("{version}, new image", { version: tag(item.current) }) : `${tag(item.current)} → ${tag(item.candidate)}`}</span> <span className="muted">· {beyondLevel(item) ? kinds.minor : kinds[item.kind]}</span>{(item.notes?.fixes.length ?? 0) > 0 && <> <Pill state="high">{t("Fixes a security advisory")}</Pill></>}</span>
  );
}

/** Newer versions of one application, how they are installed, and updating now. */
export function AppVersions({ workload, canAct, onAction }: { workload: string; canAct: boolean; onAction: (action: string, extra?: Record<string, unknown>) => void }) {
  const t = useT();
  const lang = useLang();
  const { data, reload } = useData<Versions>(`/api/workloads/${workload}/updates`);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!data) return null;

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
  const update = (items: VersionItem[]) => onAction("update", { images: Object.fromEntries(items.map((i) => [i.service, i.candidate])) });

  return (
    <Card title={t("Versions")} sub={t("A new version first has to work on a copy of your data. If it fails afterwards, data and version go back.")}
      action={canAct && <button className="btn small" disabled={busy} onClick={() => run(() => api.post(`/api/workloads/${workload}/check-updates`, {}))}><Icon name="refresh" size={14} />{busy ? t("Looking …") : t("Look for new versions")}</button>}>
      {canAct && (
        <label className="row small">{t("Install updates")}
          <select name="update-policy" className="field" style={{ width: "auto" }} value={data.policy} onChange={(e) => run(() => api.put(`/api/workloads/${workload}/update-policy`, { updates: e.target.value }))}>
            <option value="automatic">{t("Fixes by themselves, newer versions after asking")}</option>
            <option value="ask">{t("Always ask")}</option>
            <option value="off">{t("Do not offer by itself")}</option>
          </select></label>
      )}
      {error && <div className="banner warn small">{error}</div>}
      {data.error && <div className="banner warn small">{t("Not every version could be looked up: {error}", { error: data.error })}</div>}
      <Advisories data={data} />
      {data.adapter && <AdapterUpdate offer={data.adapter} canAct={canAct} onUpdate={() => onAction("update", { adapter: data.adapter?.version })} />}
      {data.items.length === 0 && !data.adapter && <Empty>{data.checked_at ? t("Up to date, checked {when}.", { when: when(data.checked_at, lang) }) : t("Not checked yet.")}</Empty>}
      {together.length > 0 && (
        <div className="item small">
          {together.map((i) => <div key={i.service + i.candidate}><VersionLine item={i} /><ReleaseNotes notes={i.notes} /></div>)}
          {canAct && <div><button className="btn small primary" onClick={() => update(together)}>{t("Update")}</button></div>}
        </div>
      )}
      {single.map((i) => (
        <div key={i.service + i.candidate} className="item small">
          <div className="row between"><VersionLine item={i} />{i.failed && <Pill state="failed">{t("Did not work")}</Pill>}</div>
          {i.failed && <span>{i.failed.reason}</span>}
          {i.kind === "major" && !i.failed && <span className="muted">{beyondLevel(i) ? t("This application installs only fix releases by itself. Read the release notes first.") : t("Major versions often change how data is stored. Read the release notes first.")}</span>}
          <ReleaseNotes notes={i.notes} />
          {canAct && <div><button className="btn small" onClick={() => update([i])}>{i.failed ? t("Try again") : t("Update")}</button></div>}
        </div>
      ))}
    </Card>
  );
}

function useMarks(): Record<Mark, string> {
  const t = useT();
  return { breaking: t("Breaking change"), migration: t("Migration"), security: t("Security") };
}

/** What changed between the running and the offered version, collapsed: the releases of the
 * application's source repository as plain text, with the lines that mention breaking
 * changes, migrations or security marked. Never rendered as HTML. */
export function ReleaseNotes({ notes }: { notes?: Notes | null }) {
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
            {external(r.url) && <a href={external(r.url)} target="_blank" rel="noopener noreferrer">{t("On GitHub")}</a>}
          </div>
          {r.published && <span className="muted">{when(r.published, lang)}</span>}
          <div className="release-text">
            {r.lines.map((line, k) => (
              <div key={k} className={line.marks.length ? "marked" : undefined}>
                {line.marks.map((m) => <span key={m} className={`mark ${m}`}>{labels[m]}</span>)}
                {line.text || "\u00a0"}
              </div>
            ))}
          </div>
          {r.cut && <span className="muted">{t("Shortened. Read all of it at the source.")}</span>}
        </div>
      ))}
      {notes.more > 0 && <span className="muted">{t("Releases in between that are not shown: {count}.", { count: notes.more })}</span>}
      {notes.problem && <span className="muted">{notes.problem}</span>}
      {external(notes.source) && <a href={external(notes.source)} target="_blank" rel="noopener noreferrer">{t("Source repository")}</a>}
    </details>
  );
}

/** Security advisories the running version is in, and which offered version fixes each. */
function Advisories({ data }: { data: Versions }) {
  const t = useT();
  const found = data.advisories ?? [];
  const problems = data.advisory_problems ?? [];
  if (found.length === 0 && problems.length === 0) return null;
  return (
    <div className="item small" data-testid="advisories">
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
          {external(a.url) && <a href={external(a.url)} target="_blank" rel="noopener noreferrer">{t("Read the advisory")}</a>}
        </div>
      ))}
      {problems.map((p) => <span key={p.service} className="muted">{p.text}</span>)}
    </div>
  );
}

/** A newer version of the application's adapter, with what it changes and updating to it. */
function AdapterUpdate({ offer, canAct, onUpdate }: { offer: AdapterOffer; canAct: boolean; onUpdate: () => void }) {
  const t = useT();
  return (
    <div className="item small" data-testid="adapter-update">
      <div className="row between"><b>{t("Adapter {before} → {after}", { before: offer.current ?? "–", after: offer.version })}</b>{offer.failed && <Pill state="failed">{t("Did not work")}</Pill>}</div>
      <span className="muted">{t("A newer version of the description OpsTend runs this application from. It is built again from it; settings, secrets and data stay.")}</span>
      {offer.changes.length > 0 ? <ul className="small">{offer.changes.map((c) => <li key={c}>{c}</li>)}</ul> : <span>{t("Nothing changes that runs.")}</span>}
      {offer.asks && !offer.blocked && <span className="muted">{t("It may reach more than before, so it never installs by itself.")}</span>}
      {offer.failed && <span>{offer.failed.reason}</span>}
      {offer.blocked && <div className="banner warn small">{offer.blocked}</div>}
      {canAct && !offer.blocked && <div><button className="btn small primary" onClick={onUpdate}>{offer.failed ? t("Try again") : t("Update")}</button></div>}
    </div>
  );
}

/** Newer application versions across the fleet, for the Updates page. */
export function AllAppVersions() {
  const t = useT();
  const { data } = useData<Versions[]>("/api/app-updates");
  if (!data || data.length === 0) return null;
  return (
    <Card title={t("Applications")} flush>
      {data.map((a) => (
        <a key={a.workload} className="item small" href={href(`/apps/${a.workload}`)} style={{ color: "inherit" }}>
          <div className="row between"><b>{a.name}</b>{(a.items.some((i) => i.failed) || a.adapter?.failed) && <Pill state="failed">{t("Did not work")}</Pill>}</div>
          {a.adapter && <span>{t("Adapter {before} → {after}", { before: a.adapter.current ?? "–", after: a.adapter.version })}</span>}
          {a.items.map((i) => <VersionLine key={i.service + i.candidate} item={i} />)}
        </a>
      ))}
    </Card>
  );
}
