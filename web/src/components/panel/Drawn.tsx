// The rows of a table drawn as a flow or a timeline (panel 1.1); the table stays underneath.
import { Flow, Timeline } from "../../look/drawings";
import { distinct, useShow } from "./common";
import type { Row } from "./Table";
import type { Section } from "./types";

/** How many stations a drawing shows; the table under it has all of them. */
export const STATIONS = 30;

export function Drawn({ section, name, rows }: { section: Extract<Section, { type: "table" }>; name: string; rows: Row[] }) {
  const show = useShow();
  const column = (key: string | undefined) => section.columns.find((c) => c.key === key);
  const read = (row: Row, key: string | undefined) => (key && row[key] !== undefined && row[key] !== null && row[key] !== "" ? show(row[key], column(key)?.format) : undefined);
  const drawn = rows.slice(0, STATIONS);
  if (drawn.length === 0) return null;
  const keys = distinct(drawn, (row, place) => String(row[section.key] ?? place));
  const things = drawn.map((row) => ({ key: keys.get(row)!, name: read(row, section.name) ?? "–", note: read(row, section.note) }));
  const label = `${name}: ${things.map((thing) => thing.name).join(", ")}`;
  return (
    <div className="body">
      {section.draw === "flow"
        ? <Flow label={label} stages={things.map((thing, i) => ({ things: [thing], by: read(drawn[i], section.by) }))} />
        : <Timeline label={label} events={things.map((thing, i) => ({
            ...thing, when: show(drawn[i][section.when ?? ""], "datetime"), by: section.by && drawn[i][section.by] === "person" ? "person" as const : "opstend" as const,
          }))} />}
    </div>
  );
}
