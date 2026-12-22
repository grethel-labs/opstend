// The sides of one thing. With addresses they are links, without they switch in place.
import { useRef, type KeyboardEvent } from "react";
import { go, href } from "../../lib";
import { Sketch } from "../../look/Sketch";
import type { ControlSpec } from "../types";
import { useElement } from "../useElement";
import "./tabs.css";

export interface TabItem {
  /** Its short name in the index: "config". */
  key: string;
  name: string;
  count?: number;
  /** Its address; without one `onSelect` is told. */
  path?: string;
}

type Props = {
  /** The tabs are elements below this id; `null` only for components/ui.tsx. */
  id: string | null;
  /** What the tabs are of, read out. */
  name?: string;
  items: readonly TabItem[];
  current: string;
  onSelect?: (key: string) => void;
  /** They go onto a second line on a narrow screen instead of scrolling out of sight. */
  wrap?: boolean;
};

const STEPS: Record<string, (at: number, last: number) => number> = {
  ArrowRight: (at, last) => (at === last ? 0 : at + 1), ArrowLeft: (at, last) => (at === 0 ? last : at - 1), Home: () => 0, End: (_, last) => last,
};

export function Tabs({ id, name, items, current, onSelect, wrap = false }: Props) {
  const row = useRef<HTMLDivElement>(null);
  const className = wrap ? "tabs wrap" : "tabs";
  const tabs = items.map((item) => <Tab key={item.key} id={id === null ? null : `${id}/${item.key}`} item={item} chosen={item.key === current} onSelect={onSelect} />);
  if (!onSelect) return <nav className={className} aria-label={name}>{tabs}</nav>;
  const move = (e: KeyboardEvent) => {
    const to = STEPS[e.key]?.(items.findIndex((i) => i.key === current), items.length - 1);
    if (to === undefined) return;
    e.preventDefault();
    onSelect(items[to].key);
    row.current?.querySelectorAll<HTMLElement>("[role=tab]")[to]?.focus();
  };
  return <div ref={row} className={className} role="tablist" aria-label={name} onKeyDown={move}>{tabs}</div>;
}

function Tab({ id, item, chosen, onSelect }: { id: string | null; item: TabItem; chosen: boolean; onSelect?: (key: string) => void }) {
  const { key, name, count, path } = item;
  const open = async () => {
    if (onSelect) onSelect(key);
    else if (path !== undefined) go(path);
    return { ok: true } as const;
  };
  const spec: ControlSpec | null = id === null ? null : { id, kind: "tab", name, value: chosen ? "chosen" : undefined, share: "value", actions: [{ name: "open", effect: "look", run: open }] };
  const el = useElement(spec);
  const inside = <>{chosen && <Sketch shape="underline" />}{name}{count ? <span className="muted"> · {count}</span> : null}</>;
  return onSelect
    ? <button {...el} type="button" role="tab" aria-selected={chosen} tabIndex={chosen ? 0 : -1} onClick={open}>{inside}</button>
    : <a {...el} href={href(path ?? "")} aria-current={chosen ? "page" : undefined}>{inside}</a>;
}
