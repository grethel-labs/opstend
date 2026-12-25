// The answers of the configuration endpoints (docs/design-app-config.md, "Interfaces").

export type Origin = "default" | "person" | "generated" | "composed" | "service" | "subscription";
export type Target = { kind: "env" | "file" | "action"; name: string; service?: string | null };
export type FoundIn = "vault-person" | "vault-household" | "openbao-person" | "openbao-household" | "typed" | "nowhere" | "gone";
export type SourceState = "changed" | "gone" | "waits" | "unreadable";
/** `bound_to`: "household" | "person:<name>" | "typed"; `note`: one sentence in the reader's language, null when `state` is null. */
export type Binding = { service: string; field: string; bound_to: string; found_in: FoundIn; state: SourceState | null; note: string | null; take?: boolean };

export type ConfigItem = {
  name: string; label: string; help: string;
  type: "string" | "number" | "boolean" | "secret" | "select"; options: string[];
  value: unknown; set: boolean; required: boolean; origin: Origin;
  editable: boolean; why_not: string | null; revealable: boolean; changed_at: string | null;
  targets: Target[]; subscription: Binding | null;
};
export type BlockKind = "settings" | "secrets" | "subscriptions" | "services";
export type ConfigBlock = { kind: BlockKind; items: ConfigItem[] };
export type Need = { name: string; kind: "missing" | "unbound" | "newer"; text: string };
export type HistoryEntry = {
  at: string; by: string; settings: string[]; secrets: string[]; job: string | null;
  state: "done" | "taken_back" | "failed";
};
export type AppConfig = {
  application: string; adapter_version: string;
  openbao: { path: string; state: "ready" | "sealed" | "down" | "none" };
  secrets_held: number; // the stored secrets, counted like Settings, Secrets
  blocks: ConfigBlock[]; needs: Need[]; history: HistoryEntry[];
};
export type ConfigExport = { adapter: string; adapter_version: string; settings: Record<string, unknown>; left_out: string[] };
