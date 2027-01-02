/** A value with its source, or the reason why there is none. There is no default for the second case. */
export type Observation =
  | { readonly kind: "known"; readonly value: string; readonly source: string }
  | { readonly kind: "unknown"; readonly reason: "never_read" | "unreachable" | "unreadable" | "expired" };
