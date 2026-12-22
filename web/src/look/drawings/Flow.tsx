// What leads to what: boxes with arrows between them, from left to right, and from top to
// bottom where there is no room. For what flows where and for a way with named steps.
import { Fragment } from "react";
import { Sketch } from "../Sketch";
import { Box, Drawing, type Thing } from "./Drawing";

export interface Stage {
  /** One thing, or several that stand side by side at this place. */
  things: readonly Thing[];
  /** What is said along the arrow that leads here: "MQTT", "every night". */
  by?: string;
}

export function Flow({ label, stages }: { label: string; stages: readonly Stage[] }) {
  return (
    <Drawing kind="flow" label={label} things={stages.flatMap((stage) => stage.things)}>
      <div className="flow-row">
        {stages.map(({ things, by }, place) => (
          <Fragment key={things.map((thing) => thing.key).join(" ")}>
            {place > 0 && (
              <div className="flow-way">
                {by && <span>{by}</span>}
                <i className="flow-right"><Sketch shape="right" /></i>
                <i className="flow-down"><Sketch shape="down" /></i>
              </div>
            )}
            <div className="flow-stage">{things.map((thing) => <Box key={thing.key} thing={thing} />)}</div>
          </Fragment>
        ))}
      </div>
    </Drawing>
  );
}
