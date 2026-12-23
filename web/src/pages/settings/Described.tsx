// One setting, drawn from what the server says about it. The page gives only what the list
// cannot: the heading it stands under, a sentence for a choice, a picture of a way to choose.
import type { ReactNode } from "react";
import { Setting, type Option } from "../../elements";
import { useT } from "../../lib";
import type { Draft, Entry } from "./draft";

type Props = {
  draft: Draft;
  id: string;
  /** The heading it stands under; the group's name is not said again. */
  under?: string;
  options?: readonly Option[];
  look?: "menu" | "chips" | "list";
  /** Said instead of the list's name and help: a page that shows one of several ways. */
  name?: string;
  help?: ReactNode;
  /** The sentence that stands over the box: the same one is not said again below a setting. */
  said?: string;
  /** What else follows from choosing a value, such as the usual port of an encryption. */
  after?: (value: string) => void;
  disabled?: string | false;
  field?: string;
  "data-zorec"?: string;
};

/** "Loop limits: At most" under the heading "Loop limits" is "At most". */
const short = (name: string, under?: string) => (under && name.startsWith(under) ? name.slice(under.length).replace(/^\s*[:：]\s*/, "") : name);

/** The value behind what was chosen in a menu, where none is "". */
function chosen(entry: Entry, text: string) {
  const option = entry.limits.options?.find((o) => String(o.value ?? "") === text);
  return option ? option.value : text;
}

export function Described({ draft, id, under, options, look, disabled, field, name, help, said, after, ...data }: Props) {
  const t = useT();
  const entry = draft.entries.get(id);
  if (!entry) return null;
  const value = draft.value(id);
  const common = {
    ...data, id, name: name ?? short(entry.name, under), help: help ?? (entry.help && entry.help !== said ? entry.help : undefined), disabled, field: field ?? id,
    edited: draft.changed.includes(id),
  };
  const offered: readonly Option[] = options ?? (entry.limits.options ?? []).map((o) => ({ value: String(o.value ?? ""), name: o.label }));
  switch (entry.type) {
    case "yes-no": return <Setting {...common} type="yes-no" value={value === true} onChange={(v) => draft.set(id, v)} />;
    // "" stands for none: a browser's menu knows only texts.
    case "choice": return <Setting {...common} type="choice" look={look} options={offered} value={String(value ?? "")} onChange={(v) => { draft.set(id, chosen(entry, v)); after?.(v); }} />;
    case "list": return <Setting {...common} type="list" options={entry.limits.options ? offered : undefined} value={(value ?? []) as string[]} onChange={(v) => draft.set(id, v)} />;
    // The box stays empty: what is stored is never shown, and left empty it stays.
    case "secret": return <Setting {...common} type="secret" set={entry.set ?? undefined} typed={draft.secrets[id] ?? ""} onTyped={(v) => draft.setSecret(id, v)}
      origin={entry.set ? t("A value is stored. Left empty, it stays.") : undefined} />;
    case "number": return options
      ? <Setting {...common} type="choice" look={look} options={options} value={String(value ?? "")} onChange={(v) => draft.set(id, v)} />
      : <Setting {...common} type="number" value={String(value ?? "")} onChange={(v) => draft.set(id, v)} />;
    default: if (options) return <Setting {...common} type="choice" look={look} options={options} value={String(value ?? "")} onChange={(v) => draft.set(id, v)} />;
      return <Setting {...common} type="text" inputType={entry.limits.format === "time" ? "time" : undefined} value={String(value ?? "")} onChange={(v) => draft.set(id, v)} />;
  }
}

/** The names of what is changed. */
export function changesOf(draft: Draft): string[] {
  return [
    ...draft.changed.map((id) => draft.entries.get(id)?.name ?? id),
    ...Object.keys(draft.secrets).filter((id) => draft.secrets[id]).map((id) => draft.entries.get(id)?.name ?? id),
  ];
}
