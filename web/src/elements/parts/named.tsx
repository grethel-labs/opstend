// How every part says who it is.
import type { ReactNode } from "react";
import { Inside } from "../Page";

/** `id: null` is for a part that looks right and is not in the index: the copy box and the
 * small words of components/ (a state, an alert). A page gives an id and a name. */
export type Named = { id: string; name: string } | { id: null; name?: string };

/** Attributes for tests, passed on to the node of the part. */
export type Data = { [key: `data-${string}`]: string | boolean | undefined };

/** What is in here belongs to the part with this id. */
export const Within = ({ of, children }: { of: string | null; children: ReactNode }) =>
  of === null ? children : <Inside of={of}>{children}</Inside>;
