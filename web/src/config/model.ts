// What the tab Settings and secrets keeps in mind between a change and its job; no React here.
import type { Job } from "../api";
import type { AppConfig, BlockKind, ConfigBlock } from "./types";

export const BLOCK_ORDER: BlockKind[] = ["settings", "secrets", "subscriptions", "services"];

/** Changes typed on the tab and not applied yet. Typed secrets live only here, never in storage. */
export type Pending = {
  settings: Record<string, unknown>;
  secrets: Record<string, string>;
  subscriptions: Record<string, string>; // service -> "household" | "person:<name>" | "typed"
};
export const NOTHING: Pending = { settings: {}, secrets: {}, subscriptions: {} };

/** The blocks in the design's order; an empty one is not shown. */
export function visibleBlocks(config: AppConfig): ConfigBlock[] {
  return BLOCK_ORDER.map((kind) => config.blocks.find((b) => b.kind === kind)).filter((b): b is ConfigBlock => !!b && b.items.length > 0);
}

export function pendingCount(p: Pending): number {
  return Object.keys(p.settings).length + Object.values(p.secrets).filter(Boolean).length + Object.keys(p.subscriptions).length;
}

/** The body of POST /api/workloads/{id}/settings; `subscriptions` only when one was chosen. */
export function body(p: Pending): Record<string, unknown> {
  const secrets = Object.fromEntries(Object.entries(p.secrets).filter(([, v]) => v));
  return Object.keys(p.subscriptions).length ? { settings: p.settings, secrets, subscriptions: p.subscriptions } : { settings: p.settings, secrets };
}

const OVER = new Set(["succeeded", "failed", "rolled_back", "rejected", "cancelled"]);
export const ended = (state: string) => OVER.has(state);
const isConfigure = (j: Job) => j.steps.some((s) => s.action === "workload.configure");

/** The settings job still under way, newest first in `jobs`. A preview nobody sent on is left out. */
export function activeJob(jobs: Job[]): Job | null {
  return jobs.find((j) => isConfigure(j) && !ended(j.state) && j.state !== "previewed") ?? null;
}

/** The names a settings job changes, from its step (values of secrets are never in a job). */
export function pendingFromJob(job: Job): string[] {
  const step = job.steps.find((s) => s.action === "workload.configure");
  const names = (key: string) => Object.keys((step?.params[key] as Record<string, unknown> | undefined) ?? {});
  return [...names("settings"), ...names("secrets")];
}

export type Imported = { settings: Record<string, unknown>; skipped: string[] } | { error: "broken" } | { error: "foreign"; adapter: string };

/** Read an export of this application's settings. Only settings that can be changed here and
 * differ from what runs are taken; secrets and unknown names are skipped and named. */
export function parseImport(text: string, adapter: string, config: AppConfig): Imported {
  let file: { adapter?: unknown; settings?: unknown };
  try {
    file = JSON.parse(text);
  } catch {
    return { error: "broken" };
  }
  if (!file || typeof file !== "object" || !file.settings || typeof file.settings !== "object") return { error: "broken" };
  if (file.adapter !== adapter) return { error: "foreign", adapter: String(file.adapter ?? "–") };
  const plain = config.blocks.find((b) => b.kind === "settings")?.items ?? [];
  const settings: Record<string, unknown> = {};
  const skipped: string[] = [];
  for (const [name, raw] of Object.entries(file.settings as Record<string, unknown>)) {
    const spec = plain.find((i) => i.name === name);
    if (!spec || !spec.editable) {
      skipped.push(name);
      continue;
    }
    const value = spec.type === "number" ? Number(raw) : spec.type === "boolean" ? raw === true || raw === "true" : String(raw);
    if (spec.type === "number" && Number.isNaN(value)) skipped.push(name);
    else if (value !== spec.value) settings[name] = value;
  }
  return { settings, skipped };
}
