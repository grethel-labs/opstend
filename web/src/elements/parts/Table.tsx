// A list whose rows have columns. On a phone each row becomes a card, so nothing has to be
// scrolled sideways to be read.
import type { ReactNode } from "react";
import { Inside } from "../Page";
import type { ElementSpec } from "../types";
import { useElement } from "../useElement";
import { rowSpec, useList, type Listed } from "./List";
import type { Data } from "./named";
import "./list.css";

export interface Column<T> {
  key: string;
  name: string;
  cell: (item: T) => ReactNode;
  /** Numbers stand under each other digit by digit. */
  numbers?: boolean;
}

type Props<T> = Listed<T> & Data & { columns: Column<T>[]; empty?: ReactNode };

export function Table<T>({ id, name, items, idOf, nameOf, stateOf, columns, empty, ...data }: Props<T>) {
  const list = { id, name, items, idOf, nameOf, stateOf };
  const el = useList(list);
  if (items.length === 0) return <div {...data} {...el}>{empty && <div className="empty">{empty}</div>}</div>;
  return (
    <div {...data} {...el} className="table-wrap" role="group" aria-label={name} tabIndex={0}>
      <table className="cards-sm">
        <thead><tr>{columns.map((c) => <th key={c.key} scope="col">{c.name}</th>)}</tr></thead>
        <tbody><Inside of={id}>{items.map((item) => <Line key={idOf(item)} spec={rowSpec(list, item)} item={item} columns={columns} />)}</Inside></tbody>
      </table>
    </div>
  );
}

function Line<T>({ spec, item, columns }: { spec: ElementSpec; item: T; columns: Column<T>[] }) {
  return (
    <tr {...useElement(spec)}>
      <Inside of={spec.id}>{columns.map((c) => <td key={c.key} data-label={c.name} className={c.numbers ? "num" : undefined}>{c.cell(item)}</td>)}</Inside>
    </tr>
  );
}
