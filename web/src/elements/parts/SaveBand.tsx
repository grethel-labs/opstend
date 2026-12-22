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
  /** How many values are changed; without any there is no band. */
  changes: number;
  /** What saving is called here: "Put forward as a job". */
  save: string;
  /** Opens the preview or the confirmation. */
  onSave: () => Promise<ActionResult>;
  onDiscard: () => void;
  busy?: boolean;
  /** What else a person should know before saving. */
  children?: ReactNode;
};

export function SaveBand(props: Props) {
  return props.changes > 0 ? <Band {...props} /> : null;
}

function Band({ id, changes, save, onSave, onDiscard, busy, children, ...data }: Props) {
  const t = useT();
  const tn = useTn();
  const band = useRef<HTMLDivElement>(null);
  const count = tn("{count} change, not saved", "{count} changes, not saved", changes);
  const el = useElement({ id, kind: "section", name: t("Unsaved changes"), value: count });
  useLayoutEffect(() => { enter(band.current!, "band"); }, []);
  return (
    <div ref={band} className="saveband" role="region" aria-label={t("Unsaved changes")}>
      <div {...data} {...el}>
        <Within of={id}>
          <span role="status">{count}{children && <> · {children}</>}</span>
          <Button id={`${id}/discard`} name={t("Discard")} effect="draft" onPress={onDiscard} />
          <Button id={`${id}/save`} name={save} look="primary" effect="change" busy={busy} onPress={onSave} />
        </Within>
      </div>
    </div>
  );
}
