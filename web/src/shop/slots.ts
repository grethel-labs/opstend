import { useT } from "../lib";
import type { Program } from "./types";

export type SlotSetup = { slot: string; label: string; path: string; admin: boolean; replacesInstall: boolean };

/** The one table of slots that have a page to set them up. Never a program id: what an adapter
 * fills is its own word (`Variant.provides`). */
export function useSlotSetups() {
  const t = useT();
  const table: SlotSetup[] = [
    { slot: "public-entry", label: t("Set up public access"), path: "/settings?tab=entry", admin: false, replacesInstall: true },
    { slot: "ai-model", label: t("Set up Inference"), path: "/settings?tab=inference", admin: true, replacesInstall: false },
  ];
  return (p: Pick<Program, "variants">) => table.filter((row) => p.variants.some((v) => v.provides?.includes(row.slot)));
}
