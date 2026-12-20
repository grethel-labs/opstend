import { useEffect } from "react";

/** Leads an old address to its new place and replaces it in the history, so Back does not return to it. */
export function Redirect({ to }: { to: string }) {
  useEffect(() => { window.location.replace(`#${to}`); }, [to]);
  return null;
}
