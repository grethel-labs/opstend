// "Changed, not saved": the same band for every form, at the lower edge of the screen.
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { StillWaiting, watchJobs } from "../../api";
import { useT, useTn } from "../../lib";
import { enter } from "../../look/motion";
import { Button } from "../controls/Button";
import { addForm, formsChanged, pageOf, type Form } from "../leave";
import type { ActionResult } from "../types";
import { useElement } from "../useElement";
import { Within, type Data } from "./named";
import "./saveband.css";

type Props = Data & {
  id: string;
  /** How many values are changed; without any, and without `status`, there is no band. */
  changes: number;
  /** What saving is called here: "Put forward as a job". */
  save: string;
  /** Opens the preview or the confirmation. Without it there is nothing to save right now. */
  onSave?: () => Promise<ActionResult>;
  onDiscard: () => void;
  busy?: boolean;
  /** The words for the count, when the page has its own. */
  summary?: string;
  /** Where the job of the last save stands. The band stays while this is given. */
  status?: ReactNode;
  /** What is changed, listed below the count. */
  details?: ReactNode;
  /** Takes away a `status` that is over. */
  onClose?: () => void;
  /** What else a person should know before saving. */
  children?: ReactNode;
  /** What is typed, in any shape that JSON can write. A save that made a job holds it: leaving
   * then asks nothing, until it is changed again. Kept in memory only. */
  values: unknown;
  /** For a page that knows itself how many values are in no job; it replaces that rule. */
  unsent?: number;
  /** Where the typed values are still there; without it, the same page and tab. */
  stays?: (hash: string) => boolean;
};

export function SaveBand({ values, unsent, stays, onSave, ...props }: Props) {
  const tn = useTn();
  // What was typed when a save made a job of it.
  const [carried, setCarried] = useState<string | null>(null);
  const typed = JSON.stringify(values ?? null);
  const lost = unsent ?? (carried === typed ? 0 : props.changes);
  useLeaving(lost, props.summary ?? tn("{count} change, not saved", "{count} changes, not saved", lost), stays, props.onDiscard, typed);

  const save = onSave && (async (): Promise<ActionResult> => {
    // A job that fails or is turned down took nothing: its values are only here again.
    const off = watchJobs((outcome) => {
      setCarried(typed);
      outcome.catch((e) => {
        if (!(e instanceof StillWaiting)) setCarried((now) => (now === typed ? null : now));
      });
    });
    try {
      const result = await onSave();
      if (result.ok) setCarried(typed);
      return result;
    } finally {
      off();
    }
  });
  return props.changes > 0 || props.status ? <Band {...props} onSave={save} /> : null;
}

/** Sign the form in while leaving would lose something of it (../leave.ts). */
function useLeaving(count: number, summary: string, stays: Props["stays"], drop: () => void, typed: string) {
  const form = useRef<Form>({ count, summary, stays: () => true, drop });
  const home = useRef("");
  form.current.count = count;
  form.current.summary = summary;
  // What was typed when leaving dropped the form, which signs it out (../leave.ts).
  const droppedAs = useRef<string | null>(null);
  form.current.drop = () => { droppedAs.current = typed; drop(); };
  form.current.stays = stays ?? ((hash) => pageOf(hash) === home.current);
  const holds = count > 0;
  useLayoutEffect(() => {
    droppedAs.current = null;
    if (!holds) return;
    home.current = pageOf(location.hash);
    return addForm(form.current);
  }, [holds]);
  useLayoutEffect(() => {
    if (!holds) return;
    // A band whose "Discard" leaves something counted stays on the page: it signs in again as
    // soon as something else is typed there. (The effect above takes it away as before.)
    if (droppedAs.current !== null && droppedAs.current !== typed) {
      droppedAs.current = null;
      home.current = pageOf(location.hash);
      addForm(form.current);
    } else formsChanged();
  }, [holds, count, summary, typed]);
}

function Band({ id, changes, save, onSave, onDiscard, busy, summary, status, details, onClose, children, ...data }: Omit<Props, "values" | "unsent" | "stays">) {
  const t = useT();
  const tn = useTn();
  const band = useRef<HTMLDivElement>(null);
  const count = summary ?? tn("{count} change, not saved", "{count} changes, not saved", changes);
  const el = useElement({ id, kind: "section", name: t("Unsaved changes"), value: changes > 0 ? count : undefined });
  useLayoutEffect(() => { enter(band.current!, "band"); }, []);
  return (
    <div ref={band} className="saveband" role="region" aria-label={t("Unsaved changes")}>
      <div {...data} {...el}>
        <Within of={id}>
          <div className="saveband-words" role="status">
            {status}
            {changes > 0 && <span>{count}{children && <> · {children}</>}</span>}
            {changes > 0 && details}
          </div>
          {changes > 0 && <Button id={`${id}/discard`} name={t("Discard")} effect="draft" onPress={onDiscard} />}
          {changes > 0 && onSave && <Button id={`${id}/save`} name={save} look="primary" effect="change" busy={busy} onPress={onSave} />}
          {onClose && <Button id={`${id}/close`} name={t("Close")} look="quiet" effect="look" onPress={onClose} />}
        </Within>
      </div>
    </div>
  );
}
