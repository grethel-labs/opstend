// An update rule as a form: what is chosen is a draft, the band at the bottom puts it forward and
// a person confirms it.
import { useEffect, useState } from "react";
import { SaveBand } from "../elements";
import { useT } from "../lib";
import { useConfirm } from "./Confirm";
import { UpdateRuleChoice, useRuleWords } from "./UpdateRule";
import type { UpdateOptions, UpdateRule } from "./types";

type Value = { rule: UpdateRule; options: UpdateOptions };
const KEYS = ["majors", "wider_rights", "marked_fixes"] as const;

export function UpdateRuleForm({ id, rule, options, note, disabled, onSave }: Value & {
  id: string; note?: string | null; disabled?: boolean; onSave: (rule: UpdateRule, options: UpdateOptions) => Promise<unknown>;
}) {
  const t = useT();
  const words = useRuleWords();
  const saved = JSON.stringify({ rule, options });
  const [draft, setDraft] = useState<Value>({ rule, options });
  useEffect(() => setDraft(JSON.parse(saved) as Value), [saved]);
  const confirm = useConfirm(`${id}/confirm`);
  const names: Record<(typeof KEYS)[number], string> = {
    majors: t("Also new major versions"), wider_rights: t("Also when it may do more"), marked_fixes: t("Also fixes with a marked line in their notes"),
  };
  const changes = [
    ...(draft.rule !== rule ? [`${t("Install updates")}: ${words[draft.rule]}`] : []),
    ...(draft.rule === "autonomous" ? KEYS.filter((k) => !!draft.options[k] !== !!options[k]).map((k) => `${names[k]}: ${draft.options[k] ? t("on") : t("off")}`) : []),
  ];
  return (
    <>
      <UpdateRuleChoice id={id} rule={draft.rule} options={draft.options} note={note} disabled={disabled} onChange={(r, o) => setDraft({ rule: r, options: o })} />
      <SaveBand id={`${id}/band`} changes={changes.length} save={t("Save")} onDiscard={() => setDraft({ rule, options })}
        onSave={() => confirm.ask({
          title: t("Save the update rule?"), yes: t("Save"), run: () => onSave(draft.rule, draft.options),
          say: <ul>{changes.map((c) => <li key={c}>{c}</li>)}</ul>,
        })}
        details={<ul className="band-changes">{changes.map((c) => <li key={c}>{c}</li>)}</ul>} />
      {confirm.dialog}
    </>
  );
}
