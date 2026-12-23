// The sides of one thing. With addresses they are links, without they switch in place.
import { useRef, useSyncExternalStore, type KeyboardEvent, type ReactNode } from "react";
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
  /** `choose`: too many for a narrow screen; there one button says which is open, and pressing
   * it lists them under each other. They are the same tabs either way. */
  narrow?: "choose";
};

const STEPS: Record<string, (at: number, last: number) => number> = {
  ArrowRight: (at, last) => (at === last ? 0 : at + 1), ArrowLeft: (at, last) => (at === 0 ? last : at - 1), Home: () => 0, End: (_, last) => last,
};

const PHONE = "(max-width: 759px)";
const usePhone = () => useSyncExternalStore(
  (changed) => {
    const media = window.matchMedia(PHONE);
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  },
  () => window.matchMedia(PHONE).matches,
);

export function Tabs({ id, name, items, current, onSelect, wrap = false, narrow }: Props) {
  const phone = usePhone();
  const row = useRef<HTMLDivElement>(null);
  const className = wrap ? "tabs wrap" : "tabs";
  const tabs = items.map((item) => <Tab key={item.key} id={id === null ? null : `${id}/${item.key}`} item={item} chosen={item.key === current} onSelect={onSelect} />);
  if (narrow === "choose" && phone) return <Chooser name={name} chosen={items.find((i) => i.key === current)}>{tabs}</Chooser>;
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

/** The arrows only move here, Enter chooses: a choice that opened every tab it passes would
 * close under the finger. */
function Chooser({ name, chosen, children }: { name?: string; chosen?: TabItem; children: ReactNode }) {
  const box = useRef<HTMLDetailsElement>(null);
  const move = (e: KeyboardEvent) => {
    if (e.key === "Escape" && box.current?.open) {
      box.current.open = false;
      box.current.querySelector("summary")?.focus();
    }
    const tabs = [...box.current!.querySelectorAll<HTMLElement>("[role=tab], a")];
    const to = STEPS[{ ArrowDown: "ArrowRight", ArrowUp: "ArrowLeft" }[e.key] ?? e.key]?.(tabs.indexOf(document.activeElement as HTMLElement), tabs.length - 1);
    if (to === undefined) return;
    e.preventDefault();
    tabs[to]?.focus();
  };
  const picked = (e: { target: EventTarget }) => {
    if (!(e.target as Element).closest("[role=tab], a") || !box.current) return;
    box.current.open = false;
    box.current.querySelector("summary")?.focus();
  };
  return (
    <details ref={box} className="tabs-choose" onKeyDown={move}>
      <summary><Sketch shape="box" />{name && <span className="muted">{name}: </span>}<b>{chosen?.name}</b><span aria-hidden="true"> ▾</span></summary>
      <div className="tabs-list" role="tablist" aria-label={name} aria-orientation="vertical" onClick={picked}>{children}</div>
    </details>
  );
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
