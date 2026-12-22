// A machine as a box with what runs on it inside.
import { Sketch } from "../Sketch";
import { Box, Drawing, Words, type Thing } from "./Drawing";

/** `machine` has two trays, `switch` a row of ports, `cloud` is somewhere else. */
export type HostKind = "machine" | "switch" | "cloud";

export function HostBox({ label, host, kind = "machine", inside }: { label: string; host: Thing; kind?: HostKind; inside: readonly Thing[] }) {
  return (
    <Drawing kind={`hostbox hostbox-${kind}`} label={label} things={[host, ...inside]}>
      <Sketch shape="box" />
      <div className="hostbox-head"><i className="hostbox-sign" /><Words thing={host} /></div>
      {inside.length > 0 && <div className="hostbox-inside">{inside.map((thing) => <Box key={thing.key} thing={thing} />)}</div>}
    </Drawing>
  );
}
