// The setting "ask a person before an application gets their entry", on the page whose
// entries it is about (design-element-system.md, section 9).
import { Section } from "../elements";
import { useT } from "../lib";
import { Band } from "../pages/settings/Band";
import { Described } from "../pages/settings/Described";
import { useDraft, useSettings, type Entry } from "../pages/settings/draft";

export function AskFirst() {
  const { entries, reload } = useSettings();
  // Under the services: it arrives by itself and moves nothing a person is about to press.
  if (!entries) return null;
  return <Chosen entries={entries} reload={reload} />;
}

function Chosen({ entries, reload }: { entries: Map<string, Entry>; reload: () => unknown }) {
  const t = useT();
  const draft = useDraft(entries, reload);
  return (
    <Section id="subscriptions/agreement" name={t("Agreement of the person")}>
      <div className="stack">
        <Described draft={draft} id="subscriptions/ask-first" />
        <Band id="subscriptions/agreement/band" draft={draft} save={() => draft.save()} />
      </div>
    </Section>
  );
}
