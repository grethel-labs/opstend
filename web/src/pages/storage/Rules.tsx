// Which locations every backup goes to, in which order, and how many copies each keeps.
import { useState } from "react";
import { api } from "../../api";
import { Button, Field, Row, SaveBand, Section, Setting, Text, type ActionResult } from "../../elements";
import { useT } from "../../lib";
import { ConfirmYourself } from "../Users";
import { Note, sayings, useConfirmation, type BackupTarget, type Keep, type State } from "./common";

const KEEP: Keep = { daily: 7, weekly: 4, monthly: 6 };
const MOST: Keep = { daily: 366, weekly: 520, monthly: 240 };

export function Rules({ data, names, reload }: { data: State; names: Record<string, string>; reload: () => void }) {
  const t = useT();
  const [list, setList] = useState<BackupTarget[] | null>(null);
  const { mine, setMine, missing } = useConfirmation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const shown = list ?? data.rules.backup_targets;
  const append = new Set(data.locations.filter((l) => l.append_only).map((l) => l.id));
  const unused = data.locations.filter((l) => !l.replaced_on && !shown.some((x) => x.location === l.id));
  // Those in the rules stand first, in their order; one that is ticked joins at the end.
  const options = [...shown.map((x) => ({ value: x.location, name: names[x.location] ?? x.location })), ...unused.map((l) => ({ value: l.id, name: l.name }))];
  const choose = (chosen: string[]) => setList(chosen.map((id) => shown.find((x) => x.location === id) ?? { location: id, keep: KEEP }));
  const move = (i: number, by: number) => {
    const next = [...shown];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    setList(next);
  };
  async function save(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      await api.put("/api/storage/rules", { your_password: mine, backup_targets: shown });
      // The answer comes only once the job is approved: what was chosen or typed since stays.
      setList((now) => (now === list ? null : now));
      setMine((now) => (now === mine ? "" : now));
      reload();
      setBusy(false);
      return { ok: true };
    } catch (err) {
      const reason = sayings(err);
      setError(reason);
      setBusy(false);
      return { ok: false, reason };
    }
  }
  const labels: Record<keyof Keep, string> = { daily: t("Daily copies"), weekly: t("Weekly copies"), monthly: t("Monthly copies") };
  return (
    <Section id="storage/rules" name={t("Backup targets")} sub={t("Every backup is copied to each of these, in this order. A target that is down does not hold up the others.")}>
      <div className="stack">
        {shown.length === 0 && <Note id="storage/rules/none">{t("No backup goes outside the fleet. Add a storage as a backup target.")}</Note>}
        <Setting id="storage/backup-targets" name={t("Backup targets")} type="list" field="storage-targets" options={options} value={shown.map((x) => x.location)} onChange={choose} />
        <ul className="list storage-order" aria-label={t("Order of the backup targets")}>
          {shown.map((x, i) => {
            const name = names[x.location] ?? x.location;
            const id = `storage/rules/${x.location}`;
            return (
              <Row key={x.location} id={id} name={name}>
                <div className="stack small wide-line" data-testid={`target-${x.location}`}>
                  <div className="row between">
                    <b>{i + 1}. {name}</b>
                    <span className="row">
                      <Button id={`${id}/up`} name={t("Move {name} up", { name })} icon="chevron-up" iconOnly small effect="draft" disabled={i === 0 && t("It is the first one.")} onPress={() => move(i, -1)} />
                      <Button id={`${id}/down`} name={t("Move {name} down", { name })} icon="chevron-down" iconOnly small effect="draft" disabled={i === shown.length - 1 && t("It is the last one.")} onPress={() => move(i, 1)} />
                      <Button id={`${id}/out`} name={t("Take out of the rules")} small look="quiet" effect="draft" onPress={() => setList(shown.filter((_, j) => j !== i))} />
                    </span>
                  </div>
                  {append.has(x.location)
                    ? <Text id={`${id}/append-only`} name={t("Notice")} quiet>{t("This storage refuses deleting. OpsTend never thins out its copies there.")}</Text>
                    : (
                      <div className="storage-keep">
                        {(["daily", "weekly", "monthly"] as const).map((k) => (
                          <Field key={k} id={`${id}/${k}`} name={labels[k]} field={`storage-keep-${x.location}-${k}`} type="number" min={0} max={MOST[k]} value={String(x.keep[k])}
                            onChange={(v) => setList(shown.map((y, j) => (j === i ? { ...y, keep: { ...y.keep, [k]: Number(v) } } : y)))} />
                        ))}
                      </div>
                    )}
                </div>
              </Row>
            );
          })}
        </ul>
        {list && <ConfirmYourself id="storage/rules/confirm" name="account-password" label={t("Your password")} value={mine} onChange={setMine} />}
        {list && missing && <Text id="storage/rules/password-first" name={t("Notice")} quiet>{missing}</Text>}
        <SaveBand id="storage/rules/band" changes={list ? 1 : 0} values={list} save={t("Save the backup targets")} busy={busy} onSave={missing ? undefined : save}
          onDiscard={() => { setList(null); setError(null); }}
          status={error ? <span className="banner warn small" role="alert">{error}</span> : undefined} />
      </div>
    </Section>
  );
}
