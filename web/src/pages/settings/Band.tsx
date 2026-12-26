// The band of a settings page: what is changed and not yet put forward, and why the last time
// nothing happened, where it was changed.
import { SaveBand, State, Text } from "../../elements";
import { useT } from "../../lib";
import { changesOf } from "./Described";
import type { Draft } from "./draft";

export function Band({ id, draft, save }: { id: string; draft: Draft; save: () => ReturnType<Draft["save"]> }) {
  const t = useT();
  const names = changesOf(draft);
  return (
    <>
      {draft.done && <State tone="ok">{t("Saved")}</State>}
      <SaveBand id={id} changes={draft.count} values={draft.typed} save={t("Save")} onSave={save} onDiscard={draft.discard}
        status={draft.problem ? (
          <Text id={`${id}/why`} name={t("Why nothing changed")} value={draft.problem}><span className="banner warn small" role="alert">{draft.problem}</span></Text>
        ) : undefined}
        onClose={draft.problem && !draft.count ? () => draft.setProblem("") : undefined}
        details={<ul className="band-changes">{names.map((name) => <li key={name}>{name}</li>)}</ul>} />
    </>
  );
}
