// A list in groups that open and close. It is one list: its rows keep the ids they would
// have without groups, and the index names them all, also in a closed group.
import { useState, type ReactNode } from "react";
import { Inside } from "../Page";
import { Row } from "./Row";
import { rowSpec, useList, type Listed } from "./List";
import type { Data } from "./named";
import "./groups.css";

type Props<T> = Listed<T> & Data & {
  /** Which group an item is in. Groups stand in the order of their first item. */
  groupOf: (item: T) => string;
  /** What a screen reader calls the rows of a group. */
  groupName: (group: string) => string;
  /** What stands in the heading of a group, open or closed. */
  heading: (group: string, items: T[]) => ReactNode;
  /** Whether a group is open until a person opens or closes it. */
  openAtFirst: (items: T[]) => boolean;
  /** An open group scrolls inside itself instead of making the page longer. */
  bounded?: boolean;
  empty?: ReactNode;
  children: (item: T) => ReactNode;
};

export function Groups<T>({ id, name, items, idOf, nameOf, stateOf, groupOf, groupName, heading, openAtFirst, bounded, empty, children, ...data }: Props<T>) {
  const list = { id, name, items, idOf, nameOf, stateOf };
  const el = useList(list);
  const [chosen, setChosen] = useState<Record<string, boolean>>({});
  const by = new Map<string, T[]>();
  items.forEach((item) => by.set(groupOf(item), [...(by.get(groupOf(item)) ?? []), item]));
  return (
    <div {...data} {...el}>
      {items.length === 0 ? empty && <div className="empty">{empty}</div> : (
        <Inside of={id}>
          {[...by].map(([group, within]) => {
            const open = chosen[group] ?? openAtFirst(within);
            return (
              <details key={group} className="group" data-group={group} open={open}
                onToggle={(e) => { const now = e.currentTarget.open; if (now !== open) setChosen((c) => ({ ...c, [group]: now })); }}>
                <summary>{heading(group, within)}</summary>
                <ul className={bounded ? "list bounded" : "list"} aria-label={groupName(group)} tabIndex={bounded ? 0 : undefined}>
                  {within.map((item) => {
                    const { id: key, name: called, state } = rowSpec(list, item);
                    return <Row key={key} id={key} name={called} state={state}>{children(item)}</Row>;
                  })}
                </ul>
              </details>
            );
          })}
        </Inside>
      )}
    </div>
  );
}
