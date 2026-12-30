import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { HeldBack, type Held } from "./HeldBack";
import { Note } from "./Note";
import { damageWords } from "../pages/storage/common";
import { Button, Choice, List, SaveBand, Section, State, Switch, type ActionResult, type Tone, Waits } from "../elements";
import { useCan, useData, useLang, useRoute, useT, when, useTn } from "../lib";
import "../shop/shop.css";

/** Which storage locations get a copy: all backup targets, none, or the chosen ones. */
type Outside = "all" | "none" | string[];
type Policy = { enabled: boolean; every_hours: number; keep: number; test_every_days: number; outside: Outside };
type Place = { id: string; name: string; where: string };
/** `{location id: {state, at, error}}`; older records hold one flat `{to, state, error}`. */
type CopyRecord = { state?: string; error?: string; to?: string } & Record<string, unknown>;
type Backup = {
  id: string; kind: "manual" | "scheduled" | "before-update" | "before-restore" | "fetched" | "found"; state: "running" | "complete" | "failed" | "found";
  created_at: string; bytes: number; stored_name: string; same_host: boolean; downtime_s: number; error: string;
  /** What the backup added to the application's repository on the keeping host; null for a full copy. */
  added_bytes?: number | null;
  /** `not_staged`: volumes with downloads that could not be staged; the application was not started then, only its data restored. */
  restore_test: { at: string; ok: boolean; detail: string; not_staged?: string[] } | null; versions: Record<string, string | null>;
 outside?: CopyRecord | null;
  /** `partial`: taken of data a cut-off job left half written. `before_cut`: the one to restore after such a job. */
  partial?: boolean; before_cut?: boolean;
};
type Data = { policy: Policy; volumes: string[]; keeps_next: string | null; same_host: boolean; other_host_away: boolean; carries: boolean; held?: Held[]; aside?: Aside[]; suspects?: Aside[]; kept_copies?: KeptCopy[]; backups: Backup[] };
/** A damaged repository a keeping host set aside; only a person removes it. */
type Aside = { node: string; name: string; title: string; detail: string };
/** Data from before a restore without saving first, kept for a week. */
type KeptCopy = { id: string; name: string; bytes: number; until: string; host_name: string };

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** The fields of a draft that differ from `than`. */
const unlike = (draft: Partial<Policy>, than: Partial<Policy>): Partial<Policy> =>
  Object.fromEntries(Object.entries(draft).filter(([k, v]) => !same(v, than[k as keyof Policy])));

function size(bytes: number) {
  if (bytes <= 0) return "0 kB";
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(0)} MB`;
  return `${Math.max(1, Math.round(bytes / 1e3))} kB`;
}

/** A click on "Backups" leads here. What stands above still loads, so the place is held for a moment. */
function useLeadHere() {
  const at = useRoute().params.get("at") === "backups";
  const here = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!at || !ready) return;
    const show = () => here.current?.scrollIntoView({ block: "start" });
    const grows = new ResizeObserver(show);
    const stop = () => grows.disconnect();
    const over = window.setTimeout(stop, 2000);
    const person = ["wheel", "touchstart", "keydown", "pointerdown"];
    for (const name of person) window.addEventListener(name, stop, { once: true });
    show();
    grows.observe(document.body);
    return () => { stop(); window.clearTimeout(over); for (const name of person) window.removeEventListener(name, stop); };
  }, [at, ready]);
  return { here, setReady };
}

/** Backups of one application: when, where, whether they restore, and going back. */
export function Backups({ workload, canAct, onAction }: { workload: string; canAct: boolean; onAction: (action: string, extra?: Record<string, unknown>) => Promise<ActionResult> }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { data, reload, waiting } = useData<Data>(`/api/workloads/${workload}/backups`);
  // The list of storage locations is for administrators; others see what is set without names.
  const isAdmin = useCan("admin");
  const storage = useData<{ locations: Place[] }>(isAdmin ? "/api/storage" : null, ["job", "tick"]);
  const places = storage.data?.locations ?? null;
  // Only what was changed here: what another person changes meanwhile is shown and not overwritten.
  const [draft, setDraft] = useState<Partial<Policy>>({});
  // Why the last save changed nothing: the job was not approved, or did not work.
  const [problem, setProblem] = useState("");
  // Restoring OpenBao: what becomes of access data younger than the backup.
  const [newer, setNewer] = useState("all");
  const [from, setFrom] = useState("");
  // What holds right after a save, until the page has loaded it: the fields would otherwise show
  // the old rule for a moment, and choosing it then would count as no change.
  const [held, setHeld] = useState<Policy | null>(null);
  useEffect(() => setHeld(null), [data]);
  const { here, setReady } = useLeadHere();
  const shown = !!data && data.volumes.length > 0;
  useEffect(() => setReady(shown), [shown]);
  if (!data || data.volumes.length === 0) return <Waits on={waiting} />;
  const saved = held ?? data.policy;
  const p = { ...saved, ...draft };
  const changed = Object.keys(unlike(draft, saved)).length;
  const change = (field: Partial<Policy>) => setDraft((now) => unlike({ ...now, ...field }, saved));
  const base = `apps/${workload}/backups`;
  // The server answers with a job whose preview a person approves (`WaitingChange`). The rule is put
  // together as it is sent; what was changed again while the job ran stays.
  const save = async (): Promise<ActionResult> => {
    setProblem("");
    try {
      await api.put(`/api/workloads/${workload}/backup-policy`, p);
    } catch (e) {
      const reason = (e as Error).message;
      setProblem(reason);
      return { ok: false, reason };
    }
    setHeld(p);
    setDraft((now) => unlike(now, draft));
    reload();
    return { ok: true };
  };
  const kinds = { manual: t("By hand"), scheduled: t("Scheduled"), "before-update": t("Before an update"), "before-restore": t("Before a restore"), fetched: t("Brought back from outside"), found: t("Found without a record") };
  const state = (b: Backup): { tone: Tone; word: string } =>
    b.state === "found" ? { tone: "plain", word: t("Kept until you delete it") }
      : b.state !== "complete" ? (b.state === "running" ? { tone: "info", word: t("Copying") } : { tone: "bad", word: t("failed") })
      : !b.restore_test ? { tone: "plain", word: t("Not tested yet") }
      : !b.restore_test.ok ? { tone: "bad", word: t("Restore failed") }
      : b.restore_test.not_staged?.length ? { tone: "warn", word: t("Data restored, not started") }
      : { tone: "ok", word: t("Restore tested") };
  const every = [6, 24, 168].includes(p.every_hours) ? [] : [{ value: String(p.every_hours), name: tn("every {hours} hour", "every {hours} hours", p.every_hours, { hours: p.every_hours }) }];
  const testEvery = [0, 1, 7, 30].includes(p.test_every_days) ? [] : [{ value: String(p.test_every_days), name: tn("every {days} day", "every {days} days", p.test_every_days, { days: p.test_every_days }) }];
  const off = !p.enabled && t("Automatically");
  // The newest attempt to save what is there before a restore did not work: the restore may
  // still be asked for, by a person who accepts that it is then lost.
  const newest = data.backups.find((b) => b.kind === "before-restore");
  const unsaveable = newest?.state === "failed";
  // Where a backup that is gone from its machine can come from, when there is a choice.
  const sources = (places ?? []).filter((place) => data.backups.some((b) => copiesOf(b.outside, places).some((c) => c.key === place.id && c.state === "copied")));
  const restore = (b: Backup, more: Record<string, unknown> = {}) =>
    onAction("restore", { backup: b.id, ...more, ...(data.carries ? { newer } : {}), ...(from ? { location: from } : {}) });

  return (
    <div ref={here}>
      <Waits on={storage.waiting} />
      <Section id={base} name={t("Backups")} data-testid="app-backups"
        sub={t("Of {volumes}. The application stops for a moment, so the copy is consistent.", { volumes: data.volumes.join(", ") })}
        action={canAct && <Button id={`${base}/now`} name={t("Back up now")} icon="copy" look="primary" small effect="change" onPress={() => onAction("backup")} />}>
        {data.same_host && <div className="banner warn small">{data.other_host_away
          ? t("The other host cannot take a backup right now, so backups stay on the same machine. They do not survive its loss.")
          : t("There is no second host, so backups stay on the same machine. They do not survive its loss.")}</div>}
        <HeldBack id={`${base}/held`} held={data.held} />
        {(data.suspects ?? []).map((a) => (
          <div key={a.node} className="stack">
            <Note id={`${base}/suspect/${a.node}`} alert>{`${a.title}. ${a.detail}`}</Note>
            {canAct && (
              <div className="row">
                <Button id={`${base}/suspect/${a.node}/checked`} name={t("I checked the disk: start a new repository")} small effect="change" onPress={() => onAction("disk_checked", { node: a.node })} />
              </div>
            )}
          </div>
        ))}
        {(data.aside ?? []).map((a) => (
          <div key={`${a.node}/${a.name}`} className="stack">
            <Note id={`${base}/aside/${a.node}/${a.name}`}>{`${a.title}. ${a.detail}`}</Note>
            {canAct && (
              <div className="row">
                <Button id={`${base}/aside/${a.node}/${a.name}/delete`} name={t("Delete the damaged backups")} small look="quiet" effect="change" onPress={() => onAction("delete_set_aside", { node: a.node, aside: a.name })} />
              </div>
            )}
          </div>
        ))}
        {(data.kept_copies ?? []).map((k) => (
          <div key={k.id} className="stack">
            <Note id={`${base}/kept/${k.id}`}>{t("Copy of “{name}” from before a restore: {size} on {host}, kept until {date}.", { name: k.name, size: size(k.bytes), host: k.host_name, date: new Date(k.until).toLocaleDateString(lang, { dateStyle: "medium" }) })}</Note>
            {canAct && (
              <div className="row">
                <Button id={`${base}/kept/${k.id}/back`} name={t("Put back")} small look="quiet" effect="change" onPress={() => onAction("put_back_aside", { aside: k.id })} />
                <Button id={`${base}/kept/${k.id}/delete`} name={t("Delete now")} small look="quiet" effect="change" onPress={() => onAction("delete_aside", { aside: k.id })} />
              </div>
            )}
          </div>
        ))}
        {canAct && (
          <div className="app-rule">
            <Switch id={`${base}/rule/enabled`} name={t("Automatically")} field="backup-enabled" on={p.enabled} onChange={(enabled) => change({ enabled })} />
            <Choice id={`${base}/rule/every`} name={t("How often")} disabled={off} value={String(p.every_hours)} onChange={(v) => change({ every_hours: Number(v) })}
              options={[{ value: "6", name: t("every 6 hours") }, { value: "24", name: t("every night") }, { value: "168", name: t("every week") }, ...every]} />
            <Choice id={`${base}/rule/keep`} name={t("Keep")} disabled={off} value={String(p.keep)} onChange={(v) => change({ keep: Number(v) })}
              options={[...new Set([1, 3, 7, 14, 30, p.keep])].sort((a, b) => a - b).map((n) => ({ value: String(n), name: String(n) }))} />
            {(places === null || places.length > 0) && <OutsideChoice id={`${base}/rule`} policy={p} places={places} onChange={(outside) => change({ outside })} />}
            <Choice id={`${base}/rule/test`} name={t("Restore test")} disabled={off} value={String(p.test_every_days)} onChange={(v) => change({ test_every_days: Number(v) })}
              options={[{ value: "1", name: t("every day") }, { value: "7", name: t("every week") }, { value: "30", name: t("every month") }, { value: "0", name: t("never") }, ...testEvery]} />
          </div>
        )}
        {canAct && data.carries && data.backups.length > 0 && (
          <Choice id={`${base}/newer`} name={t("Access data stored after the backup, when restoring")} field="backup-newer" value={newer} onChange={setNewer}
            options={[{ value: "all", name: t("write back new and changed entries") }, { value: "new", name: t("write back new entries only") }, { value: "none", name: t("as they were at the backup") }]} />
        )}
        {canAct && sources.length > 1 && (
          <Choice id={`${base}/from`} name={t("Where a backup that is gone from its machine comes from")} value={from} onChange={setFrom}
            options={[{ value: "", name: t("the copy checked last") }, ...sources.map((p) => ({ value: p.id, name: p.name }))]} />
        )}
        <List id={`${base}/list`} name={t("Backups")} items={data.backups} idOf={(b) => b.id} nameOf={(b) => new Date(b.created_at).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}
          empty={data.keeps_next ? t("No backup yet. The first one is kept on {host}.", { host: data.keeps_next }) : t("No backup yet.")}>
          {(b) => (
            <div className="app-line small">
              <div className="row between">
                <span><b>{new Date(b.created_at).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}</b> <span className="muted">· {kinds[b.kind]} · {when(b.created_at, lang)}</span></span>
                <State tone={state(b).tone}>{state(b).word}</State>
              </div>
              {b.before_cut && <span><b>{t("The state from before the cut-off job: restore this one.")}</b></span>}
              {b.partial && <span>{t("Holds half written data, not a good state.")}</span>}
              <span className="muted">{b.state !== "complete" ? b.error
                : b.added_bytes != null ? t("{size} on {host}, {added} of it stored for the first time", { size: size(b.bytes), host: b.stored_name, added: size(b.added_bytes) })
                : t("{size} on {host}", { size: size(b.bytes), host: b.stored_name })}{b.same_host ? ` · ${t("same machine")}` : ""}{b.state === "complete" && b.downtime_s ? ` · ${t("stopped for {seconds} s", { seconds: b.downtime_s })}` : ""}</span>
              {copiesOf(b.outside, places).map((c) => c.state === "copied"
                ? <span key={c.key} className={c.damage === "affected" || c.damage === "unknown" ? undefined : "muted"}>{c.name ? t("Also copied to {name}", { name: c.name }) : t("Also outside the fleet")}{c.damage ? ` · ${damageWords(t, c.damage)}` : ""}</span>
                : c.state === "failed" ? <span key={c.key}>{c.name ? t("Not copied to {name}: {error}", { name: c.name, error: c.error }) : t("Not outside the fleet: {error}", { error: c.error })}</span> : null)}
              {b.restore_test && (!b.restore_test.ok || !!b.restore_test.not_staged?.length) && <span>{b.restore_test.detail}</span>}
              {canAct && b.state !== "running" && (
                <div className="row">
                  {b.state === "complete" && <Button id={`${base}/list/${b.id}/restore`} name={t("Restore")} icon="refresh" look={b.before_cut ? "primary" : undefined} small effect="change" onPress={() => restore(b)} />}
                  {b.state === "complete" && unsaveable && <Button id={`${base}/list/${b.id}/restore-unsaved`} name={t("Restore without saving first")} small effect="change" onPress={() => restore(b, { unsaved: true })} />}
                  {b.state === "complete" && <Button id={`${base}/list/${b.id}/verify`} name={t("Test restoring")} icon="check" small effect="change" onPress={() => onAction("verify_backup", { backup: b.id })} />}
                  <Button id={`${base}/list/${b.id}/delete`} name={t("Delete")} small look="quiet" effect="change" onPress={() => onAction("delete_backup", { backup: b.id })} />
                </div>
              )}
            </div>
          )}
        </List>
      </Section>
      <SaveBand id={`${base}/band`} changes={changed} values={draft} save={t("Save")} onSave={save} onDiscard={() => { setDraft({}); setProblem(""); }}
        status={problem && changed > 0 ? <span className="banner warn small">{problem}</span> : undefined} />
    </div>
  );
}

/** The copies of one backup outside the fleet, per location. The old flat record belongs to
 * the location it names (`to`), if that is known. */
function copiesOf(outside: CopyRecord | null | undefined, places: Place[] | null) {
  if (!outside) return [];
  if (typeof outside.state === "string") {
    const place = places?.find((p) => p.where === outside.to);
    return [{ key: "old", name: place?.name ?? "", state: outside.state, error: outside.error ?? "", damage: "" }];
  }
  return Object.entries(outside).flatMap(([id, c]) => {
    const copy = c as { state?: string; error?: string; damage?: string } | null;
    return copy && typeof copy === "object" ? [{ key: id, name: places?.find((p) => p.id === id)?.name ?? "", state: copy.state ?? "", error: copy.error ?? "", damage: copy.damage ?? "" }] : [];
  });
}

/** Whether the application's backups go to all backup targets, none or chosen locations. */
function OutsideChoice({ id, policy, places, onChange }: { id: string; policy: Policy; places: Place[] | null; onChange: (outside: Outside) => void }) {
  const t = useT();
  const mode = Array.isArray(policy.outside) ? "chosen" : policy.outside;
  const chosen = Array.isArray(policy.outside) ? policy.outside : [];
  return (
    <>
      <Choice id={`${id}/outside`} name={t("Copies outside the fleet")} field="backup-outside" disabled={!policy.enabled && t("Automatically")} value={mode}
        onChange={(v) => onChange(v === "chosen" ? (chosen.length ? chosen : places?.slice(0, 1).map((p) => p.id) ?? []) : (v as "all" | "none"))}
        options={[{ value: "all", name: t("to all backup targets") }, { value: "none", name: t("none") },
          ...(places !== null || mode === "chosen" ? [{ value: "chosen", name: t("to chosen storage only") }] : [])]} />
      {mode === "chosen" && places && (
        <span className="row" role="group" aria-label={t("Copies outside the fleet")}>
          {places.map((p) => <Switch key={p.id} id={`${id}/outside-${p.id}`} name={p.name} field={`backup-outside-${p.id}`} on={chosen.includes(p.id)}
            onChange={(on) => onChange(on ? [...chosen, p.id] : chosen.filter((x) => x !== p.id))} />)}
        </span>
      )}
    </>
  );
}
