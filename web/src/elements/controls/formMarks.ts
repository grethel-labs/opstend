// The marks a form sets on its own controls: changed, needed, wrong. They live exactly as
// long as what they say is true.
import { useLayoutEffect } from "react";
import { usePage } from "../Page";
import type { MarkKind } from "../types";

export interface FormState {
  /** The value differs from the saved one. */
  edited?: boolean;
  /** What is missing here, as a sentence. */
  missing?: string | false;
  /** What is wrong here, as a sentence. */
  problem?: string | false;
}

export function useFormMarks(id: string | null, { edited = false, missing = false, problem = false }: FormState) {
  useMark(id, "edited", edited);
  useMark(id, "missing", missing);
  useMark(id, "problem", problem);
}

function useMark(id: string | null, kind: MarkKind, why: string | boolean) {
  const page = usePage();
  useLayoutEffect(() => {
    if (id === null || !why) return undefined;
    page.mark(id, kind, why === true ? undefined : why, "form");
    return () => page.clear("form", id, kind);
  }, [page, id, kind, why]);
}
