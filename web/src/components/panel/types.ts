// What the server says about an application's panel (panel v1.1, docs/reference/panels.md).
import type { Job } from "../../api";
import type { ActionResult } from "../../elements";

export type Format = "text" | "bool" | "number" | "datetime" | "bytes" | "list";
export type Field = { key: string; label: string; format?: Format };
export type RowAction = { action: string; label: string; args: Record<string, string> };
export type Button = { action: string; label: string };

export type Section = { id?: string } & (
  | { type: "facts"; title: string; source: string; items: Field[] }
  /** `draw` and the columns it names are panel 1.1. */
  | { type: "table"; title: string; source: string; key: string; columns: Field[]; row_actions: RowAction[]; draw?: "flow" | "timeline"; name?: string; note?: string; by?: string; when?: string }
  | { type: "form"; title: string; source: string | null; submit: string }
  | { type: "actions"; title: string; actions: Button[] }
  | { type: "link"; title: string; label: string; service: string; port: number; url: string | null }
);

export type Schema = {
  type?: string | string[]; title?: string; description?: string; enum?: unknown[]; default?: unknown;
  properties?: Record<string, Schema>; required?: string[]; items?: Schema; format?: string;
  minimum?: number; maximum?: number; pattern?: string; maxLength?: number; writeOnly?: boolean;
};
export type ActionInfo = { label: string; read: boolean; role: "viewer" | "operator" | "admin"; preview: boolean; input: Schema | null };
export type PanelPage = { id: string; title: string; sections: Section[] };
export type Panel = { pages: PanelPage[]; actions: Record<string, ActionInfo> };
/** Prepares a job and shows its preview. */
export type Start = (create: () => Promise<Job>) => Promise<ActionResult>;
