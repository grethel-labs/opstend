// The contract of GET /api/apps/overview (docs/design-app-shop.md, "Interfaces").
// Field names are fixed by the design; change them only together with the design.

export type UpdateRule = "autonomous" | "automatic" | "ask" | "off";
export type ProgramStatus = "curated" | "approved" | "tested" | "draft";
export type UpdateState = "available" | "reviewing" | "scheduled" | "running" | "taken_back" | "waits" | "failed";

export type Update = {
  state: UpdateState;
  version: string;
  kind: "rebuild" | "patch" | "minor" | "major" | "adapter";
  text: string;
  step: number | null;
  steps: number | null;
  scheduled_for: string | null;
  job: string | null;
  review: string | null;
  // Why it waits, failed or was taken back, when the server says so as data of its own.
  reasons?: { text: string; kind?: string }[];
};

export type Variant = {
  adapter: string;
  label: string;
  summary: string;
  order: number;
  part: boolean;
  version: string;
  status: ProgramStatus;
  devices: string[];
  // The slots the adapter fills ("public-entry", "ai-model"); the page maps them to setup pages (slots.ts).
  provides?: string[];
  egress: "none" | "allowlist" | "internet";
  resources: { cpus: number; memory_mb: number; storage_gb: number };
};

export type Instance = {
  workload: string;
  name: string;
  variant: string | null;
  version: string;
  host_name: string | null;
  environment: "production" | "sandbox";
  state: string;
  role: "app" | "system";
  expires_at: string | null;
  checks_passed: boolean | null;
  policy: UpdateRule;
  update: Update | null;
  // The newest unfinished job of the instance, else the last one that ended while it does not run. Old nodes omit it.
  job?: { id: string; state: string; title: string } | null;
};

// A service a source offers that is not taken over yet (mark "new"): no variants.
export type Found = {
  key: string;
  release: string;
  file_url: string;
  signature: "verified" | "unsigned" | "failed" | "not_checked";
  problems: { text: string }[];
};

export type WaitingItem = {
  adapter: string; version: string; status: string; reasons: { text: string }[];
  key: string | null; // null: the pending path (draft/tested)
};

export type Program = {
  // `<program>@<adapter>` for an adapter that names a program of another place; always
  // put it through encodeURIComponent in an address.
  id: string;
  name: string;
  description: string;
  category: string;
  publisher: string | null;
  origin: "builtin" | "source" | "own";
  repository: string | null;
  version: string;
  status: ProgramStatus;
  mark: null | "new" | "draft" | "tested";
  system: boolean;
  variants: Variant[];
  instances: Instance[];
  // The most urgent piece for the tile; `items` has one entry per adapter with a waiting version.
  // status: draft | tested (pending path), waits (follow), found (a source has a newer version).
  waiting: null | { version: string; status: string; reasons: { text: string }[]; items?: WaitingItem[] };
  found: Found | null;
  // Why a program stands alone, for example an adapter that names a program of another place.
  problems: { text: string }[];
};

export type Overview = {
  checked_at: string | null;
  next_check_at: string | null;
  looking: boolean;
  interval_hours: number | null;
  sources: number;
  problems: { text: string }[];
  update_default: UpdateRule;
  programs: Program[];
};

export type Segment = "all" | "waiting" | "installed" | "available" | "updates" | "sandboxes";

/** `GET /api/apps/programs/{id}`: a Program whose variants carry their whole adapter. */
export type ProgramDetail = Omit<Program, "variants"> & { variants: (Variant & { definition: import("../pages/Apps").Adapter })[] };

// --- autonomous updates (docs/design-autonomous-updates.md, "Interfaces") ---------------------
export type UpdateOptions = { majors: boolean; wider_rights: boolean; marked_fixes?: boolean };
export type ReviewStep = {
  n: number;
  name: "found" | "notes" | "function" | "security" | "adapter" | "plan";
  state: "todo" | "running" | "ok" | "changed" | "attention" | "failed" | "skipped";
  findings: { text: string; level: "info" | "attention" | "blocker" }[];
  started_at: string | null;
  ended_at: string | null;
};
export type Review = {
  note?: string;
  id: string;
  workload: string;
  kind: Update["kind"];
  from_version: string;
  to_version: string;
  images: Record<string, string>;
  state: "running" | "passed" | "waits" | "failed" | "taken_over" | "taken_back" | "cancelled";
  step: number;
  model: string | null;
  steps: ReviewStep[];
  probes: { kind: string; target: string; ok_running: boolean | null; ok_copy: boolean; detail: string }[];
  adapter: null | { version: string; pending: string; diff: string[]; drafts: number };
  // `kind: "held"`: a person held the plan (resume with now/move); other kinds need an approval.
  reasons: { text: string; kind?: string }[];
  job: string | null;
  scheduled_for: string | null;
  created_at: string;
  updated_at: string;
};

/** One found service as `GET /api/catalog/published` gives it: what the tile's single signature sums up. */
export type FoundDetail = {
  key: string; description: string; builtin_version: string | null; newer: boolean;
  images: { service: string; image: string; pinned: string | null; signature: "verified" | "unsigned" | "failed" | "not_checked"; signer: string; detail: string }[];
  notes: { text: string }[]; problems: { text: string }[];
};
