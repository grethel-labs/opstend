// How far something is, as stations on a line: a tick at those behind, the next one hatched.
// A way whose stations have names is a `Flow`.
import { Sketch } from "../Sketch";
import { Beat } from "./Beat";
import { Drawing } from "./Drawing";
import { counted, useHowFar, type HowFar } from "./progress";

/** More stations than this do not fit beside each other on a phone. */
const STATIONS = 7;

export function Stations(props: HowFar) {
  const label = useHowFar(props);
  const { done, total } = counted(props);
  if (total > STATIONS) return <Beat {...props} />;
  return (
    <Drawing kind="stations" label={label}>
      {Array.from({ length: total }, (_, i) => (
        <i key={i} className={i < done ? "station on" : "station"}><Sketch shape="circle" fill={i === done ? "hachure" : undefined} />{i < done && "✓"}</i>
      ))}
    </Drawing>
  );
}
