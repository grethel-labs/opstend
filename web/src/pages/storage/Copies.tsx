// The newest backup of each application and where it has been copied, and what a backup
// target holds.
import { useState } from "react";
import { api, type Job } from "../../api";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Choice, List, Section, State as Pill, Text } from "../../elements";
import { useLang, useT, when } from "../../lib";
import { freeShare, LOW_SPACE, Note, olderThanADay, type Copied, type State, damageWords } from "./common";

export function Applications({ data }: { data: State }) {
  const t = useT();
  const lang = useLang();
  const targets = new Set(data.rules.backup_targets.map((x) => x.location));
  const shown = data.locations.filter((l) => targets.has(l.id) || data.applications.some((a) => a.copies[l.id]));
  const warnings: { key: string; text: string }[] = [];
  for (const l of shown) {
    const failing = data.applications.some((a) => {
      const c = a.copies[l.id];
      return c?.state === "failed" && c.at && olderThanADay(c.at);
    });
    if (failing || (l.checked.ok === false && l.checked.at && olderThanADay(l.checked.at))) warnings.push({ key: `${l.id}/failing`, text: t("Copies to {place} have not worked for a day", { place: l.name }) });
    const share = freeShare(l.checked);
    if (share !== null && share < LOW_SPACE) warnings.push({ key: `${l.id}/low`, text: t("Less than a tenth of {name} is free.", { name: l.name }) });
  }
  return (
    <Section id="storage/apps" name={t("Newest backup of each application")}>
      {warnings.length > 0 && <div className="storage-warnings">{warnings.map((w, i) => <Note key={w.key} id={`storage/apps/warning/${w.key}`} alert={i === 0}>{w.text}</Note>)}</div>}
      <List id="storage/apps/list" name={t("Applications")} items={data.applications} idOf={(a) => a.workload} nameOf={(a) => a.name} empty={t("No application keeps data.")}>
        {(a) => (
          <div className="stack small wide-line" data-testid={`app-${a.workload}`}>
            <b>{a.name}</b>
            <span className="muted">{a.backup ? t("Backup from {when}", { when: when(a.backup, lang) }) : t("No backup yet.")}</span>
            <div className="chips">
              {shown.map((l) => {
                const c = a.copies[l.id];
                const words = `${l.name} · ${c?.state === "copied" ? `${t("Outside")}${c.at ? ` ${when(c.at, lang)}` : ""}` : c?.state === "failed" ? t("failed") : t("Waiting")}${c?.verify_failed ? ` · ${t("Last check failed")}` : c?.verified ? ` · ${t("Read back and checked {when}", { when: when(c.verified, lang) })}` : ""}${c?.damage ? ` · ${damageWords(t, c.damage)}` : ""}`;
                return <span key={l.id} title={c?.verify_failed?.error || c?.error || undefined}><Pill tone={c?.damage === "affected" || c?.damage === "unknown" ? "bad" : c?.state === "copied" ? "ok" : c?.state === "failed" ? "bad" : "plain"}>{words}</Pill></span>;
              })}
            </div>
            {shown.map((l) => a.copies[l.id]?.state === "failed" && a.copies[l.id].error ? <span key={l.id}>{l.name}: {a.copies[l.id].error}</span> : null)}
          </div>
        )}
      </List>
    </Section>
  );
}

/** What a backup target holds, asked there when wanted; the target is chosen when there are several. */
export function Copies({ targets }: { targets: { id: string; name: string }[] }) {
  const t = useT();
  const lang = useLang();
  const flow = useJobFlow();
  const [copies, setCopies] = useState<Copied[] | null>(null);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (targets.length === 0) return null;
  const at = targets.find((x) => x.id === chosen) ?? targets[0];
  const look = async () => {
    setBusy(true);
    setError(null);
    try {
      setCopies(await api.get<Copied[]>(`/api/offsite/copies?location=${encodeURIComponent(at.id)}`));
    } catch (e) {
      setError(String((e as Error).message));
    }
    setBusy(false);
  };
  return (
    <Section id="storage/copies" name={t("What is there")} sub={t("To get data back when the machine that kept a backup is gone: bring a copy back, then restore it on the application's page.")}>
      <div className="storage-look">
        {targets.length > 1 && <Choice id="storage/copies/location" name={t("Storage to look in")} field="storage-copies-location" effect="look" value={at.id} onChange={(v) => { setChosen(v); setCopies(null); }}
          options={targets.map((x) => ({ value: x.id, name: x.name }))} />}
        <Button id="storage/copies/look" name={t("Look")} icon="search" small effect="look" busy={busy} onPress={look}>{busy ? t("Looking …") : t("Look")}</Button>
      </div>
      {error && <Note id="storage/copies/error" alert>{error}</Note>}
      {copies && (
        <List id="storage/copies/list" name={t("What is there")} items={copies} idOf={(c) => c.snapshot} nameOf={(c) => c.name ?? c.workload} empty={t("No copy yet.")}>
          {(c) => {
            const id = `storage/copies/list/${c.snapshot}`;
            return (
              <div className="stack small wide-line">
                <span><b>{c.name ?? c.workload}</b> <span className="muted">· {new Date(c.time).toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" })}</span></span>
                <span className="row">
                  {c.listed && <Button id={`${id}/check`} name={t("Check now")} small effect="change" onPress={() => flow.start(() => api.post<Job>("/api/offsite/verify", { workload: c.workload, location: at.id, snapshot: c.snapshot }))} />}
                  <Button id={`${id}/bring-back`} name={t("Bring back")} small effect="change" onPress={() => flow.start(() => api.post<Job>("/api/offsite/fetch", { workload: c.workload, snapshot: c.snapshot, location: at.id }))} />
                </span>
                <Text id={`${id}/snapshot`} name={t("Snapshot")} value={c.snapshot.slice(0, 12)} quiet><span className="mono">{c.snapshot.slice(0, 12)}{c.listed ? "" : ` · ${t("no longer listed here")}`}</span></Text>
              </div>
            );
          }}
        </List>
      )}
      {flow.dialog}
    </Section>
  );
}
