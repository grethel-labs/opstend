// Things of one kind under each other. A list knows its rows from its data, so the index
// can name them all, also those that are not drawn.
import { useMemo, type ReactNode } from "react";
import type { ElementSpec, ElementState, ListSpec, Rows } from "../types";
import { Inside } from "../Page";
import { useElement } from "../useElement";
import { Row } from "./Row";
import type { Data } from "./named";
import "./list.css";

export interface Listed<T> {
  id: string;
  name: string;
  items: readonly T[];
  /** The short name of an item inside the list ("101"): from the data, never its place. */
  idOf: (item: T) => string;
  nameOf: (item: T) => string;
  stateOf?: (item: T) => ElementState | undefined;
}

/** What a list says about one of its rows, whether that is drawn or not. */
export const rowSpec = <T,>({ id, idOf, nameOf, stateOf }: Listed<T>, item: T): ElementSpec =>
  ({ id: `${id}/${idOf(item)}`, kind: "row", name: nameOf(item), state: stateOf?.(item) });

export function useList<T>(list: Listed<T>) {
  const rows = useMemo<Rows>(() => ({ count: list.items.length, at: (place) => rowSpec(list, list.items[place]) }), [list.id, list.items]);
  const spec: ListSpec = { id: list.id, kind: "list", name: list.name, state: list.items.length ? undefined : "empty", rows };
  return useElement(spec);
}

type Props<T> = Listed<T> & Data & {
  /** What stands here when there is nothing. */
  empty?: ReactNode;
  children: (item: T) => ReactNode;
};

export function List<T>({ id, name, items, idOf, nameOf, stateOf, empty, children, ...data }: Props<T>) {
  const list = { id, name, items, idOf, nameOf, stateOf };
  const el = useList(list);
  const row = (item: T) => {
    const { id: key, name: called, state } = rowSpec(list, item);
    return <Row key={key} id={key} name={called} state={state}>{children(item)}</Row>;
  };
  return (
    <div {...data} {...el}>
      {items.length === 0 ? empty && <div className="empty">{empty}</div>
        : <ul className="list" aria-label={name}><Inside of={id}>{items.map(row)}</Inside></ul>}
    </div>
  );
}
