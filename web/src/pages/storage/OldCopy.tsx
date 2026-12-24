// How long the old copy of a moved application is kept: a setting, changed by a job.
import { Section } from "../../elements";
import { useT } from "../../lib";
import { Band } from "../settings/Band";
import { Described } from "../settings/Described";
import { useDraft, useSettings, type Entry } from "../settings/draft";

const ID = "storage/old-copy-days";

export function OldCopy() {
  const { entries, reload } = useSettings();
  return entries?.has(ID) ? <Days entries={entries} reload={reload} /> : null;
}

function Days({ entries, reload }: { entries: Map<string, Entry>; reload: () => unknown }) {
  const t = useT();
  const draft = useDraft(entries, reload);
  return (
    <Section id="storage/moved" name={t("Moved applications")}>
      <Described draft={draft} id={ID} field="storage-old-copy-days" />
      <Band id="storage/moved/band" draft={draft} save={() => draft.save()} />
    </Section>
  );
}
