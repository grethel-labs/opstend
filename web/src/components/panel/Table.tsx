// The rows of a panel: of a table, and under the drawing of a flow or a timeline.
import { useMemo } from "react";
import { Button, Table, type Column } from "../../elements";
import { useT } from "../../lib";
import { Loading } from "../Loading";
import { distinct, Problem, useAgreed, useShow, useSource } from "./common";
import type { Field, RowAction } from "./types";
import "./panel.css";

export type Row = Record<string, unknown>;

/** The rows a source gives: null while they come, a sentence when it did not answer. */
export function useRows(workload: string, source: string) {
  const agreed = useAgreed();
  const { data, error } = useSource<unknown>(workload, source);
  const rows = useMemo(
    () => (data && Array.isArray(data.data) ? data.data.filter((r): r is Row => typeof r === "object" && r !== null) : null),
    [data],
  );
  return { rows, problem: error ?? (data && !rows ? agreed : null) };
}

export function Rows({ id, name, rows, problem, keyed, columns, buttons = [], onRow }: {
  id: string; name: string; rows: Row[] | null; problem: string | null;
  /** The column that tells the rows apart. */
  keyed: string;
  columns: Field[];
  buttons?: RowAction[];
  /** A button on a row was pressed: does it run at once, or ask first? */
  onRow?: (button: RowAction, row: Row) => { effect: "look"; onPress: () => unknown } | { effect: "change"; onPress: () => Promise<import("../../elements").ActionResult> };
}) {
  const t = useT();
  const show = useShow();
  const keys = useMemo(() => distinct(rows ?? [], (row, place) => String(row[keyed] ?? place)), [rows, keyed]);
  if (problem) return <div className="body"><Problem id={id} text={problem} /></div>;
  if (!rows) return <Loading />;
  const cells: Column<Row>[] = columns.map((c) => ({
    key: c.key, name: c.label, numbers: c.format === "number" || c.format === "bytes", cell: (row) => show(row[c.key], c.format),
  }));
  if (buttons.length > 0 && onRow) {
    const named = distinct(buttons, (b) => b.action);
    cells.push({
      key: " actions", name: t("Actions"), cell: (row) => (
        <span className="row bare wrap">
          {buttons.map((b) => <Button key={named.get(b)} id={`${id}/${keys.get(row)}/${named.get(b)}`} name={b.label} small {...onRow(b, row)} />)}
        </span>
      ),
    });
  }
  return (
    <Table id={id} name={name} items={rows} idOf={(row) => keys.get(row)!} nameOf={(row) => keys.get(row)!} columns={cells}
      empty={t("Nothing here yet.")} data-row-actions={buttons.length > 0 && onRow ? true : undefined} />
  );
}
