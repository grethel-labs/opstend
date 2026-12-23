// A phone's width, the same line as the rules in shop.css.
import { useSyncExternalStore } from "react";

const QUERY = "(max-width: 699px)";

export const useNarrow = () => useSyncExternalStore(
  (changed) => {
    const media = window.matchMedia(QUERY);
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  },
  () => window.matchMedia(QUERY).matches,
);
