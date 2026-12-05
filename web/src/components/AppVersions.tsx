import { useState } from "react";
import { api } from "../api";
import { Card, Empty, Pill } from "./ui";
import { Icon } from "./Icon";
import { href, useData, useT, useLang, when } from "../lib";

export type VersionItem = {
  service: string; current: string; candidate: string; kind: "rebuild" | "patch" | "minor" | "major";
  failed: { reason: string; at: string } | null;
};
/** A newer version of the application's adapter: what it changes, in plain words. */
export type AdapterOffer = {
  current: string | null; version: string; images: Record<string, string>; changes: string[];
  asks: boolean; fixes_only: boolean; blocked: string; failed: { reason: string; at: string } | null;
};
export type Versions = { workload: string; name: string; policy: "automatic" | "ask" | "off"; checked_at: string | null; error: string; items: VersionItem[]; adapter: AdapterOffer | null };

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
    <span><b>{item.service}</b> <span className="mono">{item.kind === "rebuild" ? t("{version}, new image", { version: tag(item.current) }) : `${tag(item.current)} → ${tag(item.candidate)}`}</span> <span className="muted">· {beyondLevel(item) ? kinds.minor : kinds[item.kind]}</span></span>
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
      {data.adapter && <AdapterUpdate offer={data.adapter} canAct={canAct} onUpdate={() => onAction("update", { adapter: data.adapter?.version })} />}
      {data.items.length === 0 && !data.adapter && <Empty>{data.checked_at ? t("Up to date, checked {when}.", { when: when(data.checked_at, lang) }) : t("Not checked yet.")}</Empty>}
      {together.length > 0 && (
        <div className="item small">
          {together.map((i) => <VersionLine key={i.service + i.candidate} item={i} />)}
          {canAct && <div><button className="btn small primary" onClick={() => update(together)}>{t("Update")}</button></div>}
        </div>
      )}
      {single.map((i) => (
        <div key={i.service + i.candidate} className="item small">
          <div className="row between"><VersionLine item={i} />{i.failed && <Pill state="failed">{t("Did not work")}</Pill>}</div>
          {i.failed && <span>{i.failed.reason}</span>}
          {i.kind === "major" && !i.failed && <span className="muted">{beyondLevel(i) ? t("This application installs only fix releases by itself. Read the release notes first.") : t("Major versions often change how data is stored. Read the release notes first.")}</span>}
          {canAct && <div><button className="btn small" onClick={() => update([i])}>{i.failed ? t("Try again") : t("Update")}</button></div>}
        </div>
      ))}
    </Card>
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
