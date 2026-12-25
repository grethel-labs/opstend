// A test page of the demo at #/demo/parts: every base component of elements/ in every look,
// and the place its tests use (e2e/components). It is not in the navigation and only for
// whoever works on the web app, so its texts are not translated.
import { useState } from "react";
import {
  BigFact, Button, Choice, Dialog, Fact, Facts, Field, LeaveGuard, Link, List, Meter, SaveBand, Section, Setting, State, Switch, Table, Tabs, Text,
  type ActionResult, type Tone,
} from "../elements";
import "./elements-demo.css";

const GUESTS = Array.from({ length: 12 }, (_, i) => ({ key: String(100 + i), name: `Guest ${100 + i}`, host: i % 2 ? "nuc-a" : "host-b", memory: 512 * (1 + (i % 4)) }));
const TONES: Tone[] = ["ok", "warn", "bad", "info", "plain"];
const DAY_OPTIONS = [{ value: "mon", name: "Monday" }, { value: "tue", name: "Tuesday" }, { value: "wed", name: "Wednesday" }];
const WHEN = [{ value: "now", name: "At once", help: "It does not wait." }, { value: "window", name: "In the window", help: "It waits for the maintenance window." }];
const LEVELS = [{ value: "info", name: "Information" }, { value: "debug", name: "Everything", help: "Fills the disk quickly." }, { value: "off", name: "Nothing", disabled: true }];
const saved = { user: "mqtt", port: "8883", names: ["broker.example", "mqtt.example"], open: false, level: "info" };

export function PartsDemo() {
  const [form, setForm] = useState(saved);
  const [side, setSide] = useState("one");
  const [view, setView] = useState("info");
  const [note, setNote] = useState("nothing yet");
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [days, setDays] = useState<string[]>(["mon"]);
  const [when, setWhen] = useState("window");
  const [at, setAt] = useState("03:00");
  const [area, setArea] = useState("one");
  const change = (part: Partial<typeof saved>) => setForm({ ...form, ...part });
  const edited = (key: keyof typeof saved) => form[key] !== saved[key];
  const preview = async (): Promise<ActionResult> => { setOpen(true); return { ok: true, waits: "confirmation" }; };
  const unsaved = (Object.keys(saved) as (keyof typeof saved)[]).filter(edited).length;
  return (
    <main id="main" className="ed ed-parts">
      <h1>Elements and look: the base components</h1>
      <Text id="note" name="What happened">{note}</Text>

      <Section id="buttons" name="Buttons" sub="and links">
        <div className="row">
          <Button id="buttons/plain" name="Look closer" icon="search" effect="look" onPress={() => setNote("looked")} />
          <Button id="buttons/primary" name="Restart" look="primary" action="restart" effect="change" onPress={preview} />
          <Button id="buttons/danger" name="Remove" look="danger" effect="change" onPress={preview} />
          <Button id="buttons/quiet" name="Hide" look="quiet" effect="look" onPress={() => setNote("hidden")} />
          <Button id="buttons/small" name="Small" small effect="look" onPress={() => setNote("small")} />
          <Button id="buttons/icon" name="Close" icon="close" iconOnly effect="look" onPress={() => setNote("closed")} />
          <Button id="buttons/off" name="Move" disabled="The machine is switched off." effect="change" onPress={preview} />
          <Button id="buttons/busy" name="Reading" busy effect="look" onPress={() => setNote("read")} />
          <Button id="buttons/approve" name="Approve" effect="change" by="person" call="POST /api/jobs/{}/approve" onPress={preview} />
          <Link id="buttons/link" name="All jobs" look="plain" icon="list" to="/jobs" />
        </div>
        <p>Text with <Link id="buttons/inside" name="a link inside" to="/jobs" /> and <Link id="buttons/outside" name="one to the outside" href="https://example.com/" />.</p>
      </Section>

      <Section id="fields" name="Fields">
        <div className="ed-fields">
          <Field id="fields/user" name="User name" field="user" help="Sensors sign in with it." value={form.user} onChange={(user) => change({ user })} edited={edited("user")} missing={form.user === "" && "The user name is needed."} />
          <Field id="fields/host" name="Host name" share="value" value="broker" onChange={() => undefined} readOnly />
          <Field id="fields/port" name="Port" type="number" value={form.port} onChange={(port) => change({ port })} edited={edited("port")} problem={Number(form.port) > 65535 && "A port is at most 65535."} />
          <Field id="fields/password" name="Password" type="password" autoComplete="new-password" value={typed} onChange={setTyped} />
          <Field id="fields/key" name="Private key" secret lines={3} mono value={typed} onChange={setTyped} />
          <Field id="fields/off" name="Address" value="10.0.0.4" onChange={() => undefined} disabled="Set by the network." />
          <Choice id="fields/level" name="Log level" options={LEVELS} value={form.level} onChange={(level) => change({ level })} edited={edited("level")} />
          <Switch id="fields/open" name="Allow clients without a password" on={form.open} onChange={(on) => change({ open: on })} edited={edited("open")} />
        </div>
      </Section>

      <Section id="choices" name="Choices">
        <Choice id="choices/chips" name="Show" look="chips" effect="look" options={LEVELS} value={view} onChange={setView} />
        <Choice id="choices/list" name="How much is written" look="list" help="It can be changed at any time." options={LEVELS} value={view} onChange={setView} />
      </Section>

      <Section id="settings" name="Settings">
        <Setting id="settings/user" name="User name for clients" type="text" value={form.user} onChange={(user) => change({ user })} edited={edited("user")} help="Sensors and applications sign in with it." origin={<>goes to <code>MQTT_USERNAME</code></>} />
        <Setting id="settings/port" name="Port of the broker" type="number" value={form.port} onChange={(port) => change({ port })} edited={edited("port")} />
        <Setting id="settings/names" name="Public names" type="list" value={form.names} onChange={(names) => change({ names })} edited={edited("names")} />
        <Setting id="settings/open" name="Clients without a password" type="yes-no" value={form.open} onChange={(on) => change({ open: on })} edited={edited("open")} />
        <Setting id="settings/level" name="What is logged" type="choice" options={LEVELS} value={form.level} onChange={(level) => change({ level })} edited={edited("level")} />
        <Setting id="settings/days" name="Days" type="list" options={DAY_OPTIONS} value={days} onChange={setDays} />
        <Setting id="settings/how" name="How much it does" type="choice" look="chips" options={LEVELS} value={view} onChange={setView} />
        <Setting id="settings/when" name="When it runs" type="choice" look="list" options={WHEN} value={when} onChange={setWhen} />
        <Setting id="settings/at" name="Begins at" type="text" inputType="time" value={at} onChange={setAt} />
        <Setting id="settings/password" name="Password for clients" type="secret" set changedAt="2026-10-23T09:00:00Z"><Button id="settings/password/change" name="Change" small effect="draft" by="person" onPress={() => setNote("a person types it")} /></Setting>
        <Setting id="settings/token" name="Token" type="secret" set={false} />
        <Setting id="settings/fixed" name="Folder" type="text" value="/data" onChange={() => undefined} disabled="Fixed by the application." />
      </Section>

      <Section id="tabs" name="Tabs">
        <Tabs id="tabs/places" name="Places" items={[{ key: "parts", name: "Parts", path: "/demo/parts" }, { key: "ground", name: "Ground", path: "/demo/elements", count: 3 }]} current="parts" />
        <Tabs id="tabs/sides" name="Sides" items={["one", "two", "three"].map((key) => ({ key, name: `Side ${key}` }))} current={side} onSelect={setSide} />
        <Text id="tabs/side" name="Side">{`Side ${side}`}</Text>
        <Tabs id="tabs/narrow" name="Areas" narrow="choose" items={["one", "two", "three"].map((key) => ({ key, name: `Area ${key}` }))} current={area} onSelect={setArea} />
        <Text id="tabs/area" name="Area">{`Area ${area}`}</Text>
      </Section>

      <Section id="facts" name="Facts">
        <div className="grid cols-3"><BigFact id="facts/hosts" name="Hosts" value="5" hint="3 healthy" state="ok" onOpen={() => setNote("hosts opened")} /><BigFact id="facts/updates" name="Updates" value="7" hint="3 for security" /></div>
        <Facts><Fact id="facts/runs-on" name="Runs on" value="pi-sensor" /><Fact id="facts/state" name="State" value="In order" state="ok"><State tone="ok">In order</State></Fact></Facts>
        <div className="row">{TONES.map((tone) => <State key={tone} tone={tone}>{tone}</State>)}</div>
        {[40, 80, 95].map((value) => <Meter key={value} id={`facts/memory-${value}`} name={`Memory ${value}`} value={value} max={100} />)}
      </Section>

      <Section id="lists" name="Lists">
        <List id="lists/short" name="Machines" items={GUESTS.slice(0, 3)} idOf={(g) => g.key} nameOf={(g) => g.name}>{(g) => <><b>{g.name}</b><State tone="ok">running</State></>}</List>
        <List id="lists/none" name="Nothing" items={[] as typeof GUESTS} idOf={(g) => g.key} nameOf={(g) => g.name} empty="Nothing here yet.">{(g) => g.name}</List>
        <Table id="lists/guests" name="Guests" items={GUESTS} idOf={(g) => g.key} nameOf={(g) => g.name}
          columns={[{ key: "name", name: "Name", cell: (g) => <b>{g.name}</b> }, { key: "host", name: "Host", cell: (g) => g.host }, { key: "memory", name: "Memory", numbers: true, cell: (g) => `${g.memory} MB` }]} />
      </Section>

      <Dialog id="restart" name="Restart the broker" open={open} onClose={() => setOpen(false)}
        footer={<><Button id="restart/cancel" name="Cancel" effect="look" onPress={() => setOpen(false)} /><Button id="restart/go" name="Restart now" look="primary" effect="change" by="person" onPress={async () => { setOpen(false); setNote("restarted"); return { ok: true, job: "job-1" }; }} /></>}>
        <p>Clients lose their connection for a moment.</p>
        <Field id="restart/why" name="Reason" value={typed} onChange={setTyped} />
      </Dialog>
      <SaveBand id="unsaved" changes={unsaved} save="Put forward as a job" onSave={preview} onDiscard={() => setForm(saved)} />
      <LeaveGuard id="leave" count={unsaved} summary={`${unsaved} changes, not saved`} stays={(hash) => hash.startsWith("#/demo/parts")} />
    </main>
  );
}
