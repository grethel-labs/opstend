import { useT } from "../../lib";

/** How far something is. */
export interface HowFar {
  done: number;
  total: number;
  /** What it is about: "Copies checked". */
  label: string;
}

/** `done` and `total` as whole numbers that fit together. */
export function counted({ done, total }: Pick<HowFar, "done" | "total">) {
  const all = Number.isFinite(total) ? Math.max(0, Math.floor(total)) : 0;
  return { total: all, done: Number.isFinite(done) ? Math.min(all, Math.max(0, Math.floor(done))) : 0 };
}

/** The sentence of a drawing that says how far something is. */
export function useHowFar({ label, ...rest }: HowFar): string {
  const t = useT();
  const { done, total } = counted(rest);
  return t("{label}: {done} of {total} done", { label, done, total });
}
