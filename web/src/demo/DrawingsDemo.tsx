// A test page of the demo at #/demo/drawings: every drawing of look/drawings/ and the typed
// sentence. Like the other test pages it is not in the navigation and not translated.
import { useState } from "react";
import { Button, Section } from "../elements";
import { Beat, Flow, HostBox, Stations, Timeline } from "../look/drawings";
import { Typed } from "../look/Typed";
import "./elements-demo.css";

const SHORT = "Good evening. Two things wait for you.";
const LONG = "The broker runs again. It stopped at 14:02 because the disk of pi-sensor was full; I moved the old logs away, started it and checked that all five sensors report. Nothing was lost, and the next check is in an hour.";
const running = { tone: "ok", word: "running" } as const;

export function DrawingsDemo() {
  const [text, setText] = useState(SHORT);
  const say = (next: string) => () => setText(next);
  return (
    <main id="main" className="ed ed-parts">
      <h1>Elements and look: the drawings</h1>
      <Section id="typed" name="Typed sentence">
        <p className="ed-says"><Typed text={text} /></p>
        <div className="row">
          <Button id="typed/short" name="Short" effect="look" onPress={say(SHORT)} />
          <Button id="typed/long" name="Long" effect="look" onPress={say(LONG)} />
          <Button id="typed/more" name="More" effect="look" onPress={() => setText((now) => `${now} And one more sentence.`)} />
        </div>
      </Section>
      <Section id="flows" name="What leads to what">
        <Flow label="Two sensors send to the MQTT Broker on pi-sensor, and Home Assistant reads from it" stages={[
          { things: [{ key: "door", name: "Door", note: "10.20.30.7" }, { key: "yard", name: "Yard", note: "10.20.30.8" }] },
          { by: "MQTT", things: [{ key: "broker", name: "MQTT Broker", note: "on pi-sensor", state: running, to: { id: "flows/broker", path: "/apps/mqtt-broker" } }] },
          { by: "reads", things: [{ key: "home", name: "Home Assistant", note: "on nuc-c", state: { tone: "warn", word: "slow" } }] },
        ]} />
        <Flow label="The job was previewed and approved by Anna, runs now and is checked at the end" stages={[
          { things: [{ key: "preview", name: "Preview", state: { tone: "ok", word: "done" } }] },
          { things: [{ key: "approval", name: "Approval", note: "Anna, 14:02", state: { tone: "ok", word: "done" } }] },
          { things: [{ key: "run", name: "Run", state: { tone: "info", word: "runs" } }] },
          { things: [{ key: "check", name: "Check" }] },
        ]} />
      </Section>
      <Section id="hosts" name="Machines">
        <div className="grid cols-2">
          <HostBox label="nuc-a runs Media and Speech" host={{ key: "nuc-a", name: "nuc-a", note: "Proxmox VE", to: { id: "hosts/nuc-a", path: "/hosts/linux:nuc-a" } }}
            inside={[{ key: "media", name: "Media", state: running, to: { id: "hosts/media", path: "/apps/media" } }, { key: "speech", name: "Speech", state: running }]} />
          <HostBox label="The switch in the workshop has nothing on it" kind="switch" host={{ key: "sw", name: "sw-workshop", note: "8 ports" }} inside={[]} />
          <HostBox label="edge-01 is a server elsewhere and runs the public entry" kind="cloud" host={{ key: "edge", name: "edge-01", note: "elsewhere" }} inside={[{ key: "entry", name: "Public entry" }]} />
        </div>
      </Section>
      <Section id="history" name="What happened">
        <Timeline label="Restarted by OpsTend today at 14:02, changed by Anna yesterday, installed on Monday" events={[
          { key: "3", when: "today, 14:02", by: "opstend", name: "Restarted", note: "a health check failed three times", state: { tone: "ok", word: "done" } },
          { key: "2", when: "yesterday, 18:20", by: "person", name: "Port changed", note: "Anna" },
          { key: "1", when: "Monday", by: "person", name: "Installed", note: "Anna" },
        ]} />
      </Section>
      <Section id="progress" name="How far">
        <div className="ed-far"><Stations done={0} total={4} label="Ways" /><Stations done={2} total={4} label="Steps" /><Stations done={4} total={4} label="Checks" /><Stations done={3} total={9} label="Machines" /></div>
        <div className="ed-far"><Beat done={0} total={10} label="Copies" /><Beat done={7} total={10} label="Files" /><Beat done={999} total={1000} label="Rows" /><Beat done={5} total={5} label="Parts" /><Beat done={3} total={0} label="Nothing" /></div>
      </Section>
    </main>
  );
}
