import type { Observation } from "./observation";
import { text } from "./text";

const UNKNOWN = {
  never_read: "seen.unknown.never_read",
  unreachable: "seen.unknown.unreachable",
  unreadable: "seen.unknown.unreadable",
  expired: "seen.unknown.expired",
} as const;

/** Shows what was observed. An unknown value is never drawn as healthy, as zero or as empty. */
export function Seen({ observation }: { readonly observation: Observation }) {
  switch (observation.kind) {
    case "known":
      return <span data-state="known">{text("seen.known", { value: observation.value, source: observation.source })}</span>;
    case "unknown":
      return <span data-state="unknown">{text(UNKNOWN[observation.reason])}</span>;
  }
}
