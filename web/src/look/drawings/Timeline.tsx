// What happened, one below the other on a line. A filled station: OpsTend did it by itself.
// A yellow one: a person did.
import { Sketch } from "../Sketch";
import { Drawing, Words, type Thing } from "./Drawing";

export interface Event extends Thing {
  /** When, as it is to be read. */
  when: string;
  by: "opstend" | "person";
}

/** `events`: the newest first. */
export function Timeline({ label, events }: { label: string; events: readonly Event[] }) {
  return (
    <Drawing kind="timeline" label={label} things={events}>
      {events.map((event) => (
        <div key={event.key} className={`event by-${event.by}`}>
          <i className="event-station"><Sketch shape="circle" /></i>
          <span className="drawn-note">{event.when}</span>
          <div className="event-words"><Words thing={event} /></div>
        </div>
      ))}
    </Drawing>
  );
}
