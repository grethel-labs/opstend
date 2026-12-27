// Finished years of the audit log that were moved out to a storage location: the setting, the
// files, and the sentence that says since when the log in front of you starts later.
import { Section, Table, Waits } from "../elements";
import { useData, useLang, useT, when } from "../lib";
import { Band } from "../pages/settings/Band";
import { Described } from "../pages/settings/Described";
import { useDraft, useSettings, type Entry } from "../pages/settings/draft";
import { Note } from "./Note";

type Moved = { node: string; node_name: string; year: number; name: string; entries: number; where: string; at: string; early: boolean; known: boolean };

const useMoved = () => useData<{ files: Moved[] }>("/api/audit/archive", ["job"]).data?.files ?? [];

/** Under a list of log entries: what is not in it, and where it is. Nothing while nothing was
 * moved out. */
export function MovedOut({ id }: { id: string }) {
  const t = useT();
  const files = useMoved();
  if (!files.length) return null;
  const year = Math.max(...files.map((f) => f.year));
  const where = [...new Set(files.map((f) => f.where))].join(", ");
  return <Note id={id} tone="info">{t("Entries up to the year {year} were moved out of this log. Their files are in {where}.", { year: String(year), where })}</Note>;
}

export function AuditYears() {
  const { entries, error, reload } = useSettings();
  if (!entries) return error ? <Note id="audit-years/load-error" alert>{error}</Note> : <Waits on />;
  return <Chosen entries={entries} reload={reload} />;
}

function Chosen({ entries, reload }: { entries: Map<string, Entry>; reload: () => unknown }) {
  const t = useT();
  const lang = useLang();
  const draft = useDraft(entries, reload);
  const files = useMoved();
  return (
    <Section id="audit-years" name={t("Audit log")}>
      <div className="stack">
        <Described draft={draft} id="audit/archive-to" />
        {files.length > 0 && (
          <Table id="audit-years/files" name={t("Files moved out")} items={files} idOf={(f) => f.name} nameOf={(f) => f.name} columns={[
            { key: "year", name: t("Year"), cell: (f) => <><b>{f.year}</b><span className="sub">{f.node_name}</span></> },
            { key: "file", name: t("File"), cell: (f) => <><span className="mono">{f.name}</span><span className="sub">{f.where}{f.known ? "" : ` · ${t("This storage was removed from OpsTend.")}`}</span></> },
            { key: "at", name: t("Moved out"), cell: (f) => when(f.at, lang) },
          ]} />
        )}
        <Band id="audit-years/band" draft={draft} save={() => draft.save()} />
      </div>
    </Section>
  );
}
