// Who holds the memory of a machine (docs/design-memory-guard.md, stage 1): one bar by class,
// what the kernel would end first today, and what it ended. Read once when the page opens;
// nothing on the machine is changed. Names in it are chosen by others and shown as text.
import { useState } from "react";
import { api, type Job } from "../api";
import { Button, Field, List, Section, Switch, Table, Text, Waits } from "../elements";
import { gb, useCan, useData, useLang, useT, useTn, when } from "../lib";
import { useJobFlow } from "./jobFlow";
import "./hostmemory.css";

type Class = "opstend" | "system" | "base" | "production" | "people" | "unknown" | "test" | "throwaway";
type Kind = "vm" | "lxc" | "container" | "service" | "process";
type Row = { kind: Kind; id: string; name: string; class: Class; rss_mb: number; score: number; adj: number; processes: number; base?: "" | "yes" | "big" | "gpu" };
type Guest = { kind: "vm" | "lxc"; id: string; name: string; running: boolean; adj: number | null; class: Class; would: number | null };
type Takeover = {
  form: "ok" | "other";
  sum?: string;
  extra?: string[];
  guests?: Guest[];
  kept?: { path: string; adj: number; except: { name: string; adj: number }[] }[];
};
type Found = {
  takeover?: Takeover;
  /** Where a takeover stands that was started here. */
  taken?: { phase: "preparing" | "ours" | "restoring" | "unreadable"; returned?: boolean; failed?: boolean; gone?: boolean };
  earlyoom: { installed: boolean; settings: string | null; own?: string };
  /** Other programs running that end processes for memory. */
  other?: string[];
  writers: string[];
  slices: { name: string; high: string | null; max: string | null }[];
  /** OpsTend's order is set here. */
  ours: boolean;
  /** OpsTend can switch its order on or off here. */
  can: boolean;
  /** earlyoom acts here with OpsTend's settings; whether it can be switched; at about how much. */
  early: boolean;
  can_early: boolean;
  about?: { soft: number; hard: number; soft_mb: number; hard_mb: number };
};
type Held = { kind: string; id: string; name: string; mb: number; grew_mb: number | null; minutes: number | null };
type Event = { at: number; pid: number; name: string; rss_mb: number; limit: boolean; ceiling?: boolean; held?: Held[] };
export type Memory =
  | { known: false; reason: string }
  | {
      known: true; at: number;
      memory: { total_mb: number | null; available_mb: number | null; gtt_used_mb: number | null; gtt_total_mb: number | null };
      parts: { key: Class | "gtt" | "unassigned" | "free"; mb: number }[] | null;
      rows: Row[]; left_out: { groups: number; rss_mb: number };
      guard: { earlyoom: boolean; oomd: boolean }; events: Event[] | null;
      would: (Row & { share_pct: number })[] | null; found: Found | null; ceiling_mb?: number | null; promised?: { most_mb: number; least_mb: number; guests: number } | null;
    };

/** So many rows stand open. */
const ROWS_SHOWN = 10;
/** The order of the bar; each part keeps its colour, whatever else is there. */
const PARTS = ["required", "production", "people", "unknown", "test", "throwaway", "gtt", "unassigned", "free"] as const;
type Part = (typeof PARTS)[number];

export function HostMemory({ hostId }: { hostId: string }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { data, waiting } = useData<Memory>(`/api/hosts/${encodeURIComponent(hostId)}/memory`, []);
  const [all, setAll] = useState(false);
  const [left, setLeft] = useState<Set<string>>(new Set());
  const [extra, setExtra] = useState(false);
  const [without, setWithout] = useState(false);
  const [ceiling, setCeiling] = useState("");
  const canAct = useCan("operator");
  const flow = useJobFlow();
  if (!data) return <Waits on={waiting} />;
  const title = t("Who holds the memory");
  if (!data.known)
    return (
      <Section id="host/memory" name={title}>
        <Text id="host/memory/unknown" name={title} quiet>{data.reason}</Text>
      </Section>
    );
  const names: Record<Part | Class, string> = {
    required: t("Required services"), opstend: t("OpsTend"), system: t("Required services"), base: t("Basic services of the machine"),
    production: t("Production"), people: t("People's machines"), unknown: t("Not known to OpsTend"),
    test: t("Test"), throwaway: t("Throwaway"), gtt: t("Graphics memory (GTT)"),
    unassigned: t("Not assigned"), free: t("Free"),
  };
  const kinds: Record<Kind, string> = {
    vm: t("VM"), lxc: t("Container"), container: t("Podman container"), service: t("System service"), process: t("Process"),
  };
  const size = new Map<Part, number>();
  for (const part of data.parts ?? []) {
    const key: Part = part.key === "opstend" || part.key === "system" || part.key === "base" ? "required" : part.key;
    size.set(key, (size.get(key) ?? 0) + part.mb);
  }
  const parts = PARTS.filter((p) => size.has(p)).map((key) => ({ key, mb: size.get(key)! }));
  const total = data.memory.total_mb;
  const called = (r: Row) => r.name || `${kinds[r.kind]} ${r.id}`;
  const strangers = data.rows.filter((r) => r.class === "unknown" && (r.kind === "vm" || r.kind === "lxc" || r.kind === "container"));
  const setUp = [
    data.found?.earlyoom.settings !== null && data.found && t("earlyoom is set up with: {settings}", { settings: data.found.earlyoom.settings }),
    data.found?.earlyoom.own && t("{path} sets how earlyoom runs", { path: data.found.earlyoom.own }),
    ...(data.found?.other ?? []).map((name) => t("{name} already ends processes when memory runs short", { name })),
    ...(data.found?.writers ?? []).map((path) => t("{path} sets what is ended first", { path })),
    ...(data.found?.slices ?? []).map((s) => t("{name} has a memory limit ({high} / {max})", { name: s.name, high: s.high ?? "–", max: s.max ?? "–" })),
  ].filter((line): line is string => !!line);
  const set = !!data.found?.ours;
  const change = (on: boolean, title: string) =>
    flow.start(() => api.post<Job>("/api/jobs", { title, target: hostId, steps: [{ action: "host.memory_guard", params: { host: hostId, on } }] }));
  const early = (on: boolean, title: string) =>
    flow.start(() => api.post<Job>("/api/jobs", { title, target: hostId, steps: [{ action: "host.memory_guard", params: {
      host: hostId, on, early: true, soft_mb: data.found?.about?.soft_mb, hard_mb: data.found?.about?.hard_mb,
    } }] }));
  // Empty: OpsTend's own value (-1). 0: no shared ceiling.
  const typed = ceiling.trim().replace(",", ".");
  const ceilingMb = typed === "" ? -1 : Math.round(Number(typed) * 1024);
  const changeCeiling = () => flow.start(() => api.post<Job>("/api/jobs", { title: t("Change the memory ceiling for throwaway work"), target: hostId, steps: [{ action: "host.memory_guard", params: {
    host: hostId, on: true, ceiling_mb: ceilingMb,
  } }] }));
  const holder = (h: Held) => {
    const group = `${h.name || `${h.kind} ${h.id}`} ${gb(h.mb)}`;
    return (h.grew_mb ?? 0) >= 512 ? tn("{group} (+{grown} in {minutes} minute)", "{group} (+{grown} in {minutes} minutes)", h.minutes!, { group, grown: gb(h.grew_mb!), minutes: h.minutes! }) : group;
  };
  const takeover = data.found?.takeover;
  const taken = data.found?.taken;
  // What the setup holds now and OpsTend would not give by itself; each can be left out.
  // An element's id has no "/" of its own.
  const entry = (path: string) => path.slice(1).replaceAll("/", "~");
  const clamp = (n: number) => Math.max(-999, Math.min(900, n));
  const keeping = () => ({
    guests: Object.fromEntries((takeover?.guests ?? []).filter((g) => g.adj !== null && g.adj !== 0 && !left.has(`${g.kind}-${g.id}`)).map((g) => [`${g.kind}/${g.id}`, clamp(g.adj!)])),
    kept: (takeover?.kept ?? []).filter((k) => !left.has(entry(k.path))).map((k) => ({ path: k.path, adj: clamp(k.adj), except: Object.fromEntries(k.except.map((e) => [e.name, clamp(e.adj)])) })),
  });
  const take = () => flow.start(() => api.post<Job>("/api/jobs", { title: t("Take over the order set up by hand"), target: hostId, steps: [{ action: "host.memory_guard", params: {
    host: hostId, on: true, takeover: { sum: takeover?.sum, extra, keep: keeping() },
  } }] }));
  const giveBack = () => flow.start(() => api.post<Job>("/api/jobs", { title: t("Take OpsTend's memory order away"), target: hostId, steps: [{ action: "host.memory_guard", params: {
    host: hostId, on: false, ...(without ? { even_without: true } : {}),
  } }] }));
  const keepable = (id: string) => (takeover?.guests ?? []).some((g) => `${g.kind}-${g.id}` === id && g.adj !== null && g.adj !== 0) || (takeover?.kept ?? []).some((k) => entry(k.path) === id);
  const takes = takeover?.form !== "ok" ? [] : [
    ...(takeover.guests ?? []).map((g) => {
      const name = g.name || `${kinds[g.kind]} ${g.id}`;
      const would = g.would === null ? t("the kernel's own") : String(g.would);
      return {
        id: `${g.kind}-${g.id}`,
        name,
        line: g.running
          ? t("{now} now; OpsTend would set {would} ({class})", { now: g.adj ?? 0, would, class: names[g.class] })
          : t("Not running, so no value was measured; OpsTend would set {would} ({class})", { would, class: names[g.class] }),
      };
    }),
    ...(takeover.kept ?? []).map((k) => ({
      id: entry(k.path),
      name: k.path,
      line: [
        t("{now} now; OpsTend does not know it and would keep it as its own entry", { now: k.adj }),
        ...k.except.map((e) => t("{name}: {now}", { name: e.name, now: e.adj })),
      ].join(" · "),
    })),
  ];
  const guards = [data.guard.earlyoom && "earlyoom", data.guard.oomd && "systemd-oomd"].filter(Boolean).join(", ");
  return (
    <Section id="host/memory" name={title} flush>
      {data.parts && total ? (
        <div className="item">
          <div className="memory-bar" aria-hidden="true">
            {parts.filter((p) => p.mb > 0).map((p) => (
              <span key={p.key} className={`memory-${p.key}`} style={{ flexGrow: p.mb }} title={`${names[p.key]}: ${gb(p.mb)}`} />
            ))}
          </div>
          <List id="host/memory/parts" name={t("Parts of the memory")} items={parts} idOf={(p) => p.key} nameOf={(p) => names[p.key]}>
            {(p) => (
              <div className="memory-part small"><i className={`memory-${p.key}`} aria-hidden="true" /><span>{names[p.key]}</span><b>{gb(p.mb)}</b></div>
            )}
          </List>
          <span className="muted small">{t("Total: {size}", { size: gb(total) })}</span>
          {data.promised && <span className="muted small">{t("VMs that run or start with this machine may take {most} and are held {least} at least.", { most: gb(data.promised.most_mb), least: gb(data.promised.least_mb) })}</span>}
        </div>
      ) : (
        <div className="item"><Text id="host/memory/no-total" name={title} quiet>{t("Not known: how much memory the machine has and how much is free.")}</Text></div>
      )}
      {strangers.length > 0 && (
        <div className="item"><Text id="host/memory/strangers" name={names.unknown}>{t("OpsTend does not know what these are: {names}", { names: strangers.map(called).join(", ") })}</Text></div>
      )}
      {taken && (
        <div className="item">
          <Text id="host/memory/taken" name={title}>
            {taken.phase === "unreadable" ? t("The note of a takeover on this machine cannot be read. OpsTend writes nothing and switches nothing.")
              : taken.returned ? t("Your own timer was switched on again by hand. OpsTend writes nothing while it runs.")
              : taken.failed ? t("OpsTend's ranker failed, so your own setup is switched on again.")
              : taken.phase === "preparing" ? t("A takeover was not finished. Your own setup still acts.")
              : taken.phase === "restoring" ? t("The way back to your own setup is not finished yet.")
              : t("OpsTend has taken over the order set up by hand here.")}
          </Text>
          {!!data.found?.earlyoom.installed && <span className="muted small">{t("earlyoom keeps running with your settings; OpsTend does not manage it here.")}</span>}
          {canAct && taken.gone && <Switch id="host/memory/taken/without" name={t("Files of your own setup are gone: take OpsTend's order away all the same, leaving no order")} by="person" on={without} onChange={setWithout} />}
          {canAct && taken.phase !== "unreadable" && <div><Button id="host/memory/taken/back" name={t("Switch back to your own setup")} effect="change" onPress={giveBack} /></div>}
        </div>
      )}
      <div className="item">
        <b>{t("What the kernel would end first today")}</b>
        <span className="muted small">
          {set
            ? t("OpsTend's order is set here and applied again every 30 seconds.")
            : t("This is how the machine is set now. OpsTend's order is not set here.")}
        </span>
        {data.found && !data.found.can && !set && <span className="muted small">{t("OpsTend cannot take over what is already set up here yet.")}</span>}
        {canAct && data.found?.can && !taken && (
          <div>
            {set ? (
              <Button id="host/memory/order/off" name={t("Take OpsTend's order away")} effect="change" onPress={() => change(false, t("Take OpsTend's memory order away"))} />
            ) : (
              <Button id="host/memory/order/on" name={t("Set OpsTend's order")} effect="change" onPress={() => change(true, t("Set OpsTend's memory order"))} />
            )}
          </div>
        )}
        {set && data.found && (
          <span className="muted small">
            {data.found.early
              ? t("earlyoom acts here a little before the kernel has to.")
              : data.found.about
                ? t("Only the kernel acts, when nothing is left. earlyoom would act when only about {soft} GB are available.", { soft: data.found.about.soft.toLocaleString(lang) })
                : t("Only the kernel acts, when nothing is left.")}
          </span>
        )}
        {canAct && set && data.found?.can_early && (
          <div>
            {data.found.early ? (
              <Button id="host/memory/early/off" name={t("Take the early guard away")} effect="change" onPress={() => early(false, t("Take the early guard away"))} />
            ) : (
              <Button id="host/memory/early/on" name={t("Add the early guard")} effect="change" onPress={() => early(true, t("Add the early guard"))} />
            )}
          </div>
        )}
        {set && (
          <span className="muted small">
            {data.ceiling_mb
              ? t("Builds, checks of images and trial copies get {gb} GB together at most.", { gb: (data.ceiling_mb / 1024).toLocaleString(lang, { maximumFractionDigits: 1 }) })
              : t("Builds, checks of images and trial copies have no memory ceiling together.")}
          </span>
        )}
        {canAct && set && (taken ? taken.phase === "ours" : data.found?.can) && (
          <div>
            <Field id="host/memory/ceiling" name={t("Ceiling for throwaway work (GB)")} inputMode="decimal" value={ceiling} onChange={setCeiling}
              help={t("Empty: a quarter of the memory, at least 8 GB and at most half. 0: no ceiling.")} />
            <Button id="host/memory/ceiling/set" name={t("Change the ceiling")} effect="change" disabled={(Number.isNaN(ceilingMb) || ceilingMb < -1) && t("That is not a number of GB.")} onPress={changeCeiling} />
          </div>
        )}
        {flow.dialog}
      </div>
      <Table
        id="host/memory/order" name={t("What the kernel would end first today")}
        items={all ? data.rows : data.rows.slice(0, ROWS_SHOWN)} idOf={(r) => `${r.kind}-${r.id}`} nameOf={called}
        columns={[
          { key: "name", name: t("Name"), cell: (r) => <><b>{called(r)}</b><span className="sub">{kinds[r.kind]}{r.kind === "vm" || r.kind === "lxc" ? ` ${r.id}` : ""}</span></> },
          { key: "class", name: t("Class"), cell: (r) => names[r.class] },
          { key: "size", name: t("Size"), numbers: true, cell: (r) => gb(r.rss_mb) },
          { key: "score", name: t("Kernel score"), numbers: true, cell: (r) => r.score },
          { key: "adj", name: t("Adjustment"), numbers: true, cell: (r) => r.adj },
        ]}
      />
      {!all && data.rows.length > ROWS_SHOWN && (
        <div className="item"><Button id="host/memory/order/all" name={tn("Show all {count} entry", "Show all {count} entries", data.rows.length)} effect="look" onPress={() => setAll(true)} /></div>
      )}
      {data.left_out.groups > 0 && (
        <div className="item"><Text id="host/memory/left-out" name={title} quiet>{tn("{count} smaller entry is not listed ({size}).", "{count} smaller entries are not listed ({size}).", data.left_out.groups, { count: data.left_out.groups, size: gb(data.left_out.rss_mb) })}</Text></div>
      )}
      {guards && (
        <div className="item"><Text id="host/memory/guards" name={title}>{t("Also watching the memory here, not set up by OpsTend: {names}", { names: guards })}</Text></div>
      )}
      {data.would && !set && (
        <>
          <div className="item">
            <b>{t("With OpsTend's order, ended first would be")}</b>
            <span className="muted small">{t("A preview. Nothing is set on the machine.")}</span>
          </div>
          <List id="host/memory/would" name={t("With OpsTend's order, ended first would be")} items={data.would} idOf={(r) => `${r.kind}-${r.id}`} nameOf={called}>
            {(r) => (
              <div className="item small wide-line">
                <div className="row between"><b>{called(r)}</b><span className="muted">{names[r.class]}</span></div>
                {r.base === "big" && <span className="muted">{t("Holds {percent} % of the memory, so it is left as it is.", { percent: r.share_pct })}</span>}
                {r.base === "gpu" && <span className="muted">{t("Uses the graphics card, so it is left as it is.")}</span>}
                {r.class === "unknown" && r.base !== "big" && r.share_pct >= 10 && <span className="muted">{t("Holds {percent} % of the memory alone.", { percent: r.share_pct })}</span>}
              </div>
            )}
          </List>
        </>
      )}
      {data.found === null && (
        <div className="item"><Text id="host/memory/not-looked" name={title} quiet>{t("Not known: what is already set up here.")}</Text></div>
      )}
      {setUp.length > 0 && (
        <>
          <div className="item"><b>{t("Already set up here")}</b></div>
          <List id="host/memory/found" name={t("Already set up here")} items={setUp} idOf={(line) => String(setUp.indexOf(line))} nameOf={(line) => line}>
            {(line) => <div className="item small wide-line">{line}</div>}
          </List>
        </>
      )}
      {takeover && (
        <>
          <div className="item">
            <b>{t("What taking this setup over would change")}</b>
            <span className="muted small">
              {takeover.form === "ok"
                ? t("A preview from what holds right now. Nothing is changed.")
                : t("This setup is not a timer that runs a script once, so OpsTend cannot take it over.")}
            </span>
            {!!takeover.extra?.length && <span className="muted small">{t("Its script also does more than order: {words}", { words: takeover.extra.join(", ") })}</span>}
          </div>
          {canAct && takeover.form === "ok" && (
            <div className="item">
              {!!takeover.extra?.length && <Switch id="host/memory/takeover/extra" name={t("This may stop together with its timer")} by="person" on={extra} onChange={setExtra} />}
              <span className="muted small">{t("Its timer is switched off and OpsTend's applies the order instead. Its files stay as they are, and you can switch back.")}</span>
              {!!data.found?.earlyoom.installed && <span className="muted small">{t("earlyoom keeps running with your settings; OpsTend does not manage it here.")}</span>}
              <div><Button id="host/memory/takeover/start" name={t("Take over")} effect="change" disabled={!!takeover.extra?.length && !extra && t("Say first that this may stop.")} onPress={take} /></div>
            </div>
          )}
          {takes.length > 0 && (
            <List id="host/memory/takeover" name={t("What taking this setup over would change")} items={takes} idOf={(r) => r.id} nameOf={(r) => r.name}>
              {(r) => (
                <div className="item small wide-line">
                  <b>{r.name}</b><span className="muted">{r.line}</span>
                  {canAct && keepable(r.id) && <Switch id={`host/memory/takeover/${r.id}/keep`} name={t("Keep this value for {name}", { name: r.name })} by="person" on={!left.has(r.id)} onChange={(keep) => setLeft((was) => { const next = new Set(was); if (keep) next.delete(r.id); else next.add(r.id); return next; })} />}
                </div>
              )}
            </List>
          )}
        </>
      )}
      <div className="item"><b>{t("Ended for lack of memory, last 30 days")}</b></div>
      {data.events === null ? (
        <div className="item"><Text id="host/memory/no-events" name={title} quiet>{t("Not known: the kernel log could not be read.")}</Text></div>
      ) : (
        <List id="host/memory/events" name={t("Ended for lack of memory, last 30 days")} items={data.events} idOf={(e) => `${e.at}-${e.pid}`} nameOf={(e) => e.name || t("A process that is not known")}
          empty={t("Nothing was ended.")}>
          {(e) => (
            <div className="item small wide-line">
              <div className="row between"><b>{e.name || t("A process that is not known")}</b><span className="muted">{when(new Date(e.at * 1000).toISOString(), lang)}</span></div>
              {e.rss_mb > 0 && <span className="muted">{e.ceiling ? t("{size}, at the shared ceiling for throwaway work", { size: gb(e.rss_mb) }) : e.limit ? t("{size}, at its own memory limit", { size: gb(e.rss_mb) }) : t("{size}, the whole machine was out of memory", { size: gb(e.rss_mb) })}</span>}
              {!e.limit && <span className="muted">{e.held?.length ? t("Most memory before it: {list}", { list: e.held.map(holder).join(", ") }) : t("What held the memory before it is not known.")}</span>}
            </div>
          )}
        </List>
      )}
    </Section>
  );
}
