// "Changed, not saved": the same band for every form, at the lower edge of the screen.
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { useT, useTn } from "../../lib";
import { enter } from "../../look/motion";
import { Button } from "../controls/Button";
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
};

export function SaveBand(props: Props) {
  return props.changes > 0 || props.status ? <Band {...props} /> : null;
}

function Band({ id, changes, save, onSave, onDiscard, busy, summary, status, details, onClose, children, ...data }: Props) {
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
