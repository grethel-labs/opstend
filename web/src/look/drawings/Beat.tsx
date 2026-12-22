// How far something is, as strokes in a row: done ones tall and filled, open ones low.
import { Drawing } from "./Drawing";
import { counted, useHowFar, type HowFar } from "./progress";

/** More strokes than this are not told apart; each then stands for several. */
const STROKES = 24;

export function Beat(props: HowFar) {
  const label = useHowFar(props);
  const { done, total } = counted(props);
  const strokes = Math.min(total, STROKES);
  // Rounded down: the last stroke is filled only when everything is done.
  const filled = total ? Math.floor((done / total) * strokes) : 0;
  return <Drawing kind="beat" label={label}>{Array.from({ length: strokes }, (_, i) => <i key={i} className={i < filled ? "on" : undefined} />)}</Drawing>;
}
