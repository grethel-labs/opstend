// What the parts of the storage page share: the shapes the API sends, how they are said in
// words, and the confirmation with one's own password.
import { useState } from "react";
import { ApiError } from "../../api";
import { useSession, useT } from "../../lib";
import { Note } from "../../components/Note";
import "./storage.css";
import type { Held } from "../../components/HeldBack";

export type Kind = "s3" | "sftp" | "webdav" | "internxt" | "rclone" | "rest";
export type Target = {
  kind: Kind; endpoint: string; bucket: string; prefix: string; region: string; host: string; port: number; user: string; path: string; host_key: string;
  url: string; vendor: string; email: string; cacert: string;
};
/** The secrets of every kind in one place; `code` is the two-factor code of Internxt. */
export type StorageSecrets = { password: string; access_key: string; secret_key: string; ssh_key: string; login: string; remote: string; code: string };
export const EMPTY: Target = {
  kind: "s3", endpoint: "", bucket: "", prefix: "opstend", region: "", host: "", port: 22, user: "", path: "", host_key: "",
  url: "", vendor: "nextcloud", email: "", cacert: "",
};
export const NO_SECRETS: StorageSecrets = { password: "", access_key: "", secret_key: "", ssh_key: "", login: "", remote: "", code: "" };

/** The settings each kind uses; the API refuses any others. */
export const KEYS: Record<Kind, (keyof Target)[]> = {
  s3: ["endpoint", "bucket", "prefix", "region"],
  sftp: ["host", "port", "user", "path", "host_key"],
  webdav: ["url", "vendor", "user", "path"],
  internxt: ["email", "path"],
  rclone: ["path"],
  rest: ["url", "path", "cacert", "user"],
};
export const KINDS: [Kind, string][] = [["s3", "S3"], ["sftp", "SFTP"], ["webdav", "WebDAV"], ["internxt", "Internxt"], ["rclone", "rclone"], ["rest", "REST server"]];

/** What a damaged repository means for one copy in it, in words; "" if nothing is known. */
export function damageWords(t: ReturnType<typeof useT>, damage?: string | null): string {
  if (damage === "affected") return t("Affected by the damage there");
  if (damage === "read") return t("Read back and whole, although the storage there is damaged");
  if (damage === "untouched") return t("Not touched by the damage found (not read back)");
  if (damage === "unknown") return t("Extent of the damage unknown");
  return "";
}

export type Keep = { daily: number; weekly: number; monthly: number };
export type Checked = { ok?: boolean; at?: string; reachable_from?: string[]; errors?: Record<string, string>; free_bytes?: number; total_bytes?: number };
export type Location = {
  id: string; name: string; kind: Kind; target: Partial<Target>; where: string; use: string; append_only: boolean;
  own_repository_key: boolean; needs_sign_in: boolean; checked: Checked; created_at: string;
  replaced_on: string | null; start_new: { refused: string | null } | null; only_there: string[]; inside: string[]; only_there_years: number[];
};
export type BackupTarget = { location: string; keep: Keep };
export type CopyState = { state: string; at: string | null; error: string; verified?: string; verify_failed?: { at: string; error: string }; damage?: string | null };
export type State = {
  held?: Held[];
  locations: Location[];
  rules: { backup_targets: BackupTarget[] };
  applications: { workload: string; name: string; backup: string | null; copies: Record<string, CopyState> }[];
};
export type Copied = { snapshot: string; time: string; workload: string; backup: string; name: string | null; listed: boolean };

export const DAY = 24 * 3600 * 1000;
export const LOW_SPACE = 0.1;
export const olderThanADay = (iso: string) => Date.now() - new Date(iso).getTime() > DAY;

/** Where a storage is, in words, from the settings of the page that names it. */
export function whereIs(target: Partial<Target>): string {
  switch (target.kind) {
    case "s3": return `${target.endpoint}/${target.bucket}`;
    case "sftp": return `${target.user}@${target.host}:${target.path}`;
    case "internxt": return `${target.email}:${target.path ?? ""}`;
    case "rclone": return String(target.path ?? "");
    default: return `${target.url}${target.path ? `/${String(target.path).replace(/^\/+/, "")}` : ""}`;
  }
}

export function size(bytes: number) {
  if (bytes >= 1e12) return `${(bytes / 1e12).toFixed(1)} TB`;
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`;
  if (bytes >= 1e6) return `${Math.round(bytes / 1e6)} MB`;
  return `${Math.max(1, Math.round(bytes / 1e3))} kB`;
}

/** The share of a location that is free, when its last test could tell. */
export function freeShare(c: Checked): number | null {
  return typeof c.free_bytes === "number" && typeof c.total_bytes === "number" && c.total_bytes > 0 ? Math.max(c.free_bytes, 0) / c.total_bytes : null;
}

/** What the API says a change needs more: `code` (the Internxt sign-in code) or `password` (of the repository that is there). */
export function needs(err: unknown): string {
  const detail = (err as ApiError).body?.detail as { need?: string } | string | undefined;
  return typeof detail === "object" ? detail?.need ?? "" : "";
}
export function sayings(err: unknown): string {
  const detail = (err as ApiError).body?.detail as { detail?: string } | string | undefined;
  return typeof detail === "object" && detail?.detail ? detail.detail : String((err as Error).message);
}

/** The password of the account asked for with each change; the identity provider confirms otherwise. */
export function useConfirmation() {
  const { session } = useSession();
  const t = useT();
  const [mine, setMine] = useState("");
  const ready = !!mine || session.source === "oidc";
  return { mine, setMine, ready, missing: ready ? false as const : t("Enter your password first.") };
}

export { Note };
