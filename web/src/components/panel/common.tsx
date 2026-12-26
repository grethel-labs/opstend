// What the sections of a panel share: how a value reads, who may act, where data comes from.
import { useEffect, useLayoutEffect } from "react";
import { Text } from "../../elements";
import { useCan, useData, useLang, useT } from "../../lib";
import type { ActionInfo, Format } from "./types";

function bytes(value: number) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let n = value;
  let unit = 0;
  while (Math.abs(n) >= 1024 && unit < units.length - 1) {
    n /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? n : n.toFixed(n >= 100 ? 0 : 1)} ${units[unit]}`;
}

/** One value as plain text, in the reader's language. Anything unexpected is shown as it is. */
export function useShow() {
  const t = useT();
  const lang = useLang();
  return (value: unknown, format: Format = "text"): string => {
    if (value === null || value === undefined || value === "") return "–";
    if (format === "bool" && typeof value === "boolean") return value ? t("Yes") : t("No");
    if (format === "number" && typeof value === "number") return value.toLocaleString(lang);
    if (format === "bytes" && typeof value === "number") return bytes(value);
    if (format === "datetime" && typeof value === "string") {
      const d = new Date(value);
      if (!Number.isNaN(d.getTime())) return d.toLocaleString(lang, { dateStyle: "medium", timeStyle: "short" });
    }
    if (format === "list" && Array.isArray(value)) return value.map(String).join(", ") || "–";
    return typeof value === "string" ? value : JSON.stringify(value);
  };
}

/** Whether the person may run this action: viewers read; changes need the action's role. */
export function useMay() {
  const operator = useCan("operator");
  const admin = useCan("admin");
  return (info: ActionInfo | undefined) => !!info && !info.read && (info.role === "admin" ? admin : operator);
}

export function useSource<T>(workload: string, source: string | null) {
  const path = source ? `/api/workloads/${encodeURIComponent(workload)}/panel/data/${encodeURIComponent(source)}` : null;
  // Read again after a job: what a panel action changed shows without a reload.
  return useData<{ data: T }>(path, ["job"]);
}

/** A section of a panel that waits for data has its turn from the top down: its data is
 * asked for at once, but it is drawn only when everything above it is there, so that nothing
 * under a finger moves. */
export type Turn = { mark: string; shown: boolean; settle: (mark: string) => void };

/** How long what is below waits for a section, in milliseconds. */
const PATIENCE = 10_000;

/** Ends a section's turn: when its data (or why there is none) is there, or after a while
 * without an answer, so that the buttons of a service that hangs can still be reached. */
export function useSettled({ mark, settle }: Turn, settled: boolean) {
  useLayoutEffect(() => {
    if (settled) settle(mark);
  }, [settled, mark, settle]);
  useEffect(() => {
    if (settled) return;
    const timer = window.setTimeout(() => settle(mark), PATIENCE);
    return () => window.clearTimeout(timer);
  }, [settled, mark, settle]);
}

export function Problem({ id, text }: { id: string; text: string }) {
  return (
    <Text id={`${id}/problem`} name={text} data-testid="panel-problem">
      <div className="banner warn small" role="status">{text}</div>
    </Text>
  );
}

export function useAgreed() {
  const t = useT();
  return t("The service did not answer as agreed.");
}

/** The short name of each thing from the data; a second one of the same name gets a number, so
 * that no two elements carry one id. A "/" in it would read as the next step of the id. */
export function distinct<T>(items: readonly T[], nameOf: (item: T, place: number) => string) {
  const seen = new Map<string, number>();
  return new Map(items.map((item, place) => {
    const name = nameOf(item, place).replaceAll("/", "%2F");
    const times = (seen.get(name) ?? 0) + 1;
    seen.set(name, times);
    return [item, times === 1 ? name : `${name}#${times}`] as const;
  }));
}
