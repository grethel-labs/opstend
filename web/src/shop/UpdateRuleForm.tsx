// An update rule as a form: what is chosen is a draft and the band at the bottom puts it forward.
// The server answers with a job, whose preview a person approves (`WaitingChange`). A choice stays until it is saved or discarded: it is kept apart from what
// holds, so an answer that comes in later changes what it is compared with, never the choice.
import { useEffect, useState } from "react";
import { SaveBand, type ActionResult } from "../elements";
import { useT } from "../lib";
import { UpdateRuleChoice, useRuleWords } from "./UpdateRule";
import type { UpdateOptions, UpdateRule } from "./types";

type Value = { rule: UpdateRule; options: UpdateOptions };
type Chosen = { rule?: UpdateRule; options?: Partial<UpdateOptions> };
const KEYS = ["majors", "wider_rights", "marked_fixes"] as const;

type Props = Value & {
  id: string; note?: string | null; disabled?: boolean; onSave: (rule: UpdateRule, options: UpdateOptions) => Promise<unknown>;
};

export function UpdateRuleForm(props: Props) {
  // Another application starts afresh: a choice for the last one is not one for this. By key,
  // not by an effect: an effect runs after the draw and would take back a choice made meanwhile.
  return <Form key={props.id} {...props} />;
}

function Form({ id, rule, options, note, disabled, onSave }: Props) {
  const t = useT();
  const words = useRuleWords();
  // What holds: what the page loaded last, and right after a save what was saved, until the page has loaded again.
  const [held, setHeld] = useState<Value>({ rule, options });
  useEffect(() => setHeld({ rule, options }), [rule, options]);
  const [chosen, setChosen] = useState<Chosen>({});
  // Why the last save changed nothing: the job was not approved, or did not work.
  const [problem, setProblem] = useState("");
  const draft: Value = { rule: chosen.rule ?? held.rule, options: { ...held.options, ...chosen.options } };
  const choose = (r: UpdateRule, o: UpdateOptions) => setChosen({
    rule: r === draft.rule ? chosen.rule : r,
    options: { ...chosen.options, ...Object.fromEntries(KEYS.filter((k) => !!o[k] !== !!draft.options[k]).map((k) => [k, o[k]])) },
  });
  const save = async (): Promise<ActionResult> => {
    setProblem("");
    try {
      await onSave(draft.rule, draft.options);
    } catch (e) {
      const reason = (e as Error).message;
      setProblem(reason);
      return { ok: false, reason };
    }
    setHeld(draft);
    setChosen({});
    return { ok: true };
  };
  const names: Record<(typeof KEYS)[number], string> = {
    majors: t("Also new major versions"), wider_rights: t("Also when it may do more"), marked_fixes: t("Also fixes with a marked line in their notes"),
  };
  const changes = [
    ...(draft.rule !== held.rule ? [`${t("Install updates")}: ${words[held.rule]} → ${words[draft.rule]}`] : []),
    ...(draft.rule === "autonomous" ? KEYS.filter((k) => !!draft.options[k] !== !!held.options[k]).map((k) => `${names[k]}: ${draft.options[k] ? t("on") : t("off")}`) : []),
  ];
  return (
    <>
      <UpdateRuleChoice id={id} rule={draft.rule} options={draft.options} note={note} disabled={disabled} onChange={choose} />
      <SaveBand id={`${id}/band`} changes={changes.length} values={chosen} save={t("Save")} onDiscard={() => { setChosen({}); setProblem(""); }} onSave={save}
        status={problem && changes.length > 0 ? <span className="banner warn small">{problem}</span> : undefined}
        details={<ul className="band-changes">{changes.map((c) => <li key={c}>{c}</li>)}</ul>} />
    </>
  );
}
