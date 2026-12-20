import { useState } from "react";
import { api } from "../api";
import { Card, Empty, Pill } from "./ui";
import { Icon } from "./Icon";
import { useCan, useData, useLang, useT, when, useTn } from "../lib";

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
};
type Data = { policy: Policy; volumes: string[]; keeps_next: string | null; same_host: boolean; backups: Backup[] };

function size(bytes: number) {
  if (bytes <= 0) return "0 kB";
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(0)} MB`;
  return `${Math.max(1, Math.round(bytes / 1e3))} kB`;
}

/** Backups of one application: when, where, whether they restore, and going back. */
export function Backups({ workload, canAct, onAction }: { workload: string; canAct: boolean; onAction: (action: string, extra?: Record<string, unknown>) => void }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { data, reload } = useData<Data>(`/api/workloads/${workload}/backups`);
  // The list of storage locations is for administrators; others see what is set without names.
  const isAdmin = useCan("admin");
  const places = useData<{ locations: Place[] }>(isAdmin ? "/api/storage" : null, ["job", "tick"]).data?.locations ?? null;
  const [error, setError] = useState<string | null>(null);
  if (!data || data.volumes.length === 0) return null;
  const p = data.policy;

  async function change(next: Policy) {
    setError(null);
    try {
      await api.put(`/api/workloads/${workload}/backup-policy`, next);
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  const kinds = { manual: t("By hand"), scheduled: t("Scheduled"), "before-update": t("Before an update"), "before-restore": t("Before a restore"), fetched: t("Brought back from outside"), found: t("Found without a record") };

  return (
    <Card title={<span data-zorec="application-backups">{t("Backups")}</span>} sub={t("Of {volumes}. The application stops for a moment, so the copy is consistent.", { volumes: data.volumes.join(", ") })}
      action={canAct && <button className="btn small primary" onClick={() => onAction("backup")}><Icon name="copy" size={14} />{t("Back up now")}</button>}>
      {data.same_host && <div className="banner warn small">{t("There is no second host, so backups stay on the same machine. They do not survive its loss.")}</div>}
      {error && <div className="banner warn small">{error}</div>}
      {canAct && (
        <div className="row small" data-zorec="backup-policy" data-zorec-manual>
          <label className="row"><input type="checkbox" name="backup-enabled" checked={p.enabled} onChange={(e) => change({ ...p, enabled: e.target.checked })} />{t("Automatically")}</label>
          <label className="row">{t("How often")}
            <select className="field" style={{ width: "auto" }} disabled={!p.enabled} value={p.every_hours} onChange={(e) => change({ ...p, every_hours: Number(e.target.value) })}>
              <option value={6}>{t("every 6 hours")}</option><option value={24}>{t("every night")}</option><option value={168}>{t("every week")}</option>
              {![6, 24, 168].includes(p.every_hours) && <option value={p.every_hours}>{tn("every {hours} hour", "every {hours} hours", p.every_hours, { hours: p.every_hours })}</option>}
            </select></label>
          <label className="row">{t("Keep")}
            <select className="field" style={{ width: "auto" }} disabled={!p.enabled} value={p.keep} onChange={(e) => change({ ...p, keep: Number(e.target.value) })}>
              {[...new Set([1, 3, 7, 14, 30, p.keep])].sort((a, b) => a - b).map((n) => <option key={n} value={n}>{n}</option>)}
            </select></label>
          {(places === null || places.length > 0) && <OutsideChoice policy={p} places={places} onChange={(outside) => change({ ...p, outside })} />}
          <label className="row">{t("Restore test")}
            <select className="field" style={{ width: "auto" }} disabled={!p.enabled} value={p.test_every_days} onChange={(e) => change({ ...p, test_every_days: Number(e.target.value) })}>
              <option value={1}>{t("every day")}</option><option value={7}>{t("every week")}</option><option value={30}>{t("every month")}</option><option value={0}>{t("never")}</option>
              {![0, 1, 7, 30].includes(p.test_every_days) && <option value={p.test_every_days}>{tn("every {days} day", "every {days} days", p.test_every_days, { days: p.test_every_days })}</option>}
            </select></label>
        </div>
      )}
      {data.backups.length === 0 ? <Empty>{data.keeps_next ? t("No backup yet. The first one is kept on {host}.", { host: data.keeps_next }) : t("No backup yet.")}</Empty> : (
        <div>
          {data.backups.map((b) => (
            <div key={b.id} className="item small">
              <div className="row between">
                <span><b>{new Date(b.created_at).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}</b> <span className="muted">· {kinds[b.kind]} · {when(b.created_at, lang)}</span></span>
                {b.state === "found" ? <span className="pill plain">{t("Kept until you delete it")}</span>
                  : b.state !== "complete" ? <Pill state={b.state === "running" ? "verifying" : "failed"}>{b.state === "running" ? t("Copying") : t("failed")}</Pill>
                  : b.restore_test ? (!b.restore_test.ok ? <Pill state="failed">{t("Restore failed")}</Pill>
                    : b.restore_test.not_staged?.length ? <Pill state="warning">{t("Data restored, not started")}</Pill>
                    : <Pill state="ok">{t("Restore tested")}</Pill>)
                  : <span className="pill plain">{t("Not tested yet")}</span>}
              </div>
              <span className="muted">{b.state !== "complete" ? b.error
                : b.added_bytes != null ? t("{size} on {host}, {added} of it stored for the first time", { size: size(b.bytes), host: b.stored_name, added: size(b.added_bytes) })
                : t("{size} on {host}", { size: size(b.bytes), host: b.stored_name })}{b.same_host ? ` · ${t("same machine")}` : ""}{b.state === "complete" && b.downtime_s ? ` · ${t("stopped for {seconds} s", { seconds: b.downtime_s })}` : ""}</span>
              {copiesOf(b.outside, places).map((c) => c.state === "copied"
                ? <span key={c.key} className="muted">{c.name ? t("Also copied to {name}", { name: c.name }) : t("Also outside the fleet")}</span>
                : c.state === "failed" ? <span key={c.key}>{c.name ? t("Not copied to {name}: {error}", { name: c.name, error: c.error }) : t("Not outside the fleet: {error}", { error: c.error })}</span> : null)}
              {b.restore_test && (!b.restore_test.ok || !!b.restore_test.not_staged?.length) && <span>{b.restore_test.detail}</span>}
              {canAct && b.state !== "running" && (
                <div className="row">
                  {b.state === "complete" && <button className="btn small" onClick={() => onAction("restore", { backup: b.id })}><Icon name="refresh" size={14} />{t("Restore")}</button>}
                  {b.state === "complete" && <button className="btn small" onClick={() => onAction("verify_backup", { backup: b.id })}><Icon name="check" size={14} />{t("Test restoring")}</button>}
                  <button className="btn small ghost" onClick={() => onAction("delete_backup", { backup: b.id })}>{t("Delete")}</button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

/** The copies of one backup outside the fleet, per location. The old flat record belongs to
 * the location it names (`to`), if that is known. */
function copiesOf(outside: CopyRecord | null | undefined, places: Place[] | null) {
  if (!outside) return [];
  if (typeof outside.state === "string") {
    const place = places?.find((p) => p.where === outside.to);
    return [{ key: "old", name: place?.name ?? "", state: outside.state, error: outside.error ?? "" }];
  }
  return Object.entries(outside).flatMap(([id, c]) => {
    const copy = c as { state?: string; error?: string } | null;
    return copy && typeof copy === "object" ? [{ key: id, name: places?.find((p) => p.id === id)?.name ?? "", state: copy.state ?? "", error: copy.error ?? "" }] : [];
  });
}

/** Whether the application's backups go to all backup targets, none or chosen locations. */
function OutsideChoice({ policy, places, onChange }: { policy: Policy; places: Place[] | null; onChange: (outside: Outside) => void }) {
  const t = useT();
  const mode = Array.isArray(policy.outside) ? "chosen" : policy.outside;
  const chosen = Array.isArray(policy.outside) ? policy.outside : [];
  return (
    <>
      <label className="row">{t("Copies outside the fleet")}
        <select className="field" style={{ width: "auto" }} name="backup-outside" disabled={!policy.enabled} value={mode}
          onChange={(e) => onChange(e.target.value === "chosen" ? (chosen.length ? chosen : places?.slice(0, 1).map((p) => p.id) ?? []) : (e.target.value as "all" | "none"))}>
          <option value="all">{t("to all backup targets")}</option>
          <option value="none">{t("none")}</option>
          <option value="chosen" disabled={places === null && mode !== "chosen"}>{t("to chosen storage only")}</option>
        </select></label>
      {mode === "chosen" && places && (
        <span className="row" role="group" aria-label={t("Copies outside the fleet")}>
          {places.map((p) => (
            <label key={p.id} className="row"><input type="checkbox" name={`backup-outside-${p.id}`} checked={chosen.includes(p.id)}
              onChange={(e) => onChange(e.target.checked ? [...chosen, p.id] : chosen.filter((x) => x !== p.id))} />{p.name}</label>
          ))}
        </span>
      )}
    </>
  );
}
