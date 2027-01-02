// What is waiting to be updated, how it is rolled out, and which OpsTend release each node runs.
import { useState } from "react";
import { api, type Host, type Job } from "../api";
import { AllAppVersions } from "../components/AppVersions";
import { Note } from "../components/Note";
import { Loading } from "../components/Loading";
import { useLagSentence, type Lag } from "../components/OwnLag";
import { useJobFlow } from "../components/jobFlow";
import { updateProblem } from "../components/UpdateProblem";
import { Button, Link, List, Section, State, Text, type ActionResult } from "../elements";
import { useCan, useData, useIsland, useLang, useT, useTn, when } from "../lib";
import { Flow } from "../look/drawings";
import { Band } from "./settings/Band";
import { Described } from "./settings/Described";
import { useDraft, useSettings, type Entry } from "./settings/draft";
import "./care.css";

type Update = { id: string; target: string; kind: string; current: string; available: string; security: boolean; reboot: boolean; notes: string };
type Wave = { index: number; targets: string[]; reason: string };
type Own = { major?: string; major_url?: string; latest?: string; checked_at?: string; error?: string; versions: Record<string, string>; checking: boolean; lag?: Lag; proposed?: string; skipped?: string; wait_days?: number };
type Data = { opstend?: Own; updates: Update[]; waves: Wave[]; names: Record<string, string>; plan_error: string | null; next_window: string; window: { days: string[]; start: string; duration_minutes: number; timezone: string } };

export function Updates() {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data, reload, error } = useData<Data>("/api/updates");
  const { data: hosts } = useData<Host[]>("/api/hosts");
  if (error && !data) return <Note id="updates/load-error" alert>{error}</Note>;
  if (!data) return <Loading />;
  const unsure = (hosts ?? []).filter((h) => h.update_problem);
  const removes = Object.fromEntries((hosts ?? []).map((h) => [h.id, h.update_removes ?? []]));
  const groups: Record<string, Update[]> = {};
  data.updates.forEach((u) => (groups[u.target] ??= []).push(u));
  const kind: Record<string, string> = { package: t("Packages"), firmware: "Firmware", opstend: "OpsTend", app: t("Application") };
  const name = (target: string) => data.names[target] ?? target;
  const next = new Date(data.next_window).toLocaleString(lang, { weekday: "long", hour: "2-digit", minute: "2-digit" });
  return (
    <>
      <div className="page-head care-head">
        <div>
          <h1>{t("Updates")}</h1>
          <Text id="updates/about" name={t("Updates")} quiet>{t("OpsTend installs security updates in the maintenance window. Everything else runs as one coordinated rollout across all systems.")}</Text>
        </div>
        <Text id="updates/next-window" name={t("Next maintenance window")} value={next}><span className="small muted">{t("Next maintenance window")}: <b>{next}</b></span></Text>
      </div>
      {data.opstend && (data.opstend.checking || data.opstend.latest) && <OwnReleases own={data.opstend} canAct={canAct} reload={reload} />}
      <AllAppVersions />
      {unsure.length > 0 && (
        <div className="stack">
          <Note id="updates/may-be-missing">{t("Updates may be missing for these systems:")}</Note>
          <List id="updates/unsure" name={t("Updates may be missing for these systems:")} items={unsure} idOf={(h) => encodeURIComponent(h.id)} nameOf={(h) => h.name}>
            {(h) => <span><Link id={`updates/unsure/${encodeURIComponent(h.id)}/open`} name={h.name} to={`/hosts/${encodeURIComponent(h.id)}`} />: {updateProblem(t, h)}</span>}
          </List>
        </div>
      )}
      <div className="grid split">
        <Section id="updates/available" name={t("Available")}>
          <List id="updates/available/list" name={t("Available")} items={Object.keys(groups)} idOf={(g) => encodeURIComponent(g)} nameOf={name}
            empty={unsure.length ? t("No updates found.") : t("Everything is up to date.")}>
            {(target) => (
              <div className="stack small wide-line">
                <div className="row between"><b>{name(target)}</b><span className="muted">{kind[groups[target][0].kind] ?? groups[target][0].kind}</span></div>
                {(removes[target] ?? []).length > 0 && (
                  <Note id={`updates/available/list/${encodeURIComponent(target)}/removes`}>{t("Installing all updates removes {packages}. A person has to approve that.", { packages: removes[target].join(", ") })}</Note>
                )}
                {groups[target].map((u) => (
                  <div key={u.id} className="row">
                    <span className="update-name">{u.notes || (u.kind === "opstend" ? "OpsTend" : u.id)}</span>
                    <span className="mono muted">{u.current || t("new")} → {u.available}</span>
                    {u.security && <State tone="bad">{t("Security")}</State>}
                    {u.reboot && <State tone="warn">{t("Reboot")}</State>}
                  </div>
                ))}
              </div>
            )}
          </List>
        </Section>
        <Section id="updates/rollout" name={t("Coordinated rollout")} sub={t("Order that keeps quorum and updates edge devices before the core")}>
          <div className="stack">
            {data.plan_error && <Note id="updates/rollout/plan-error" alert>{data.plan_error}</Note>}
            {data.waves.length > 0 && (
              <Flow label={t("A rollout waits for the maintenance window, runs wave by wave and checks health after each.")}
                stages={[
                  { things: [{ key: "window", name: t("Window"), note: next }] },
                  { things: [{ key: "run", name: t("Run"), note: t("wave by wave") }] },
                  { things: [{ key: "check", name: t("Check"), note: t("health after each wave") }] },
                ]} />
            )}
            <ol className="steps">
              {data.waves.map((w) => (
                <li key={w.index}>
                  <span className="dot">{w.index + 1}</span>
                  <div><b>{w.targets.map(name).join(", ")}</b><div className="muted small">{w.reason}</div></div>
                </li>
              ))}
            </ol>
            {canAct && data.waves.length > 0 && (
              <div><Button id="updates/rollout/prepare" name={t("Prepare rollout")} look="primary" icon="refresh" effect="change" onPress={() => flow.start(() => api.post<Job>("/api/rollouts", {}))} /></div>
            )}
            <Text id="updates/rollout/after" name={t("After each wave")} quiet>{t("After each wave OpsTend checks health. If a wave fails, the rollout stops and the affected system returns to its previous state.")}</Text>
          </div>
        </Section>
      </div>
      {flow.dialog}
    </>
  );
}

const RULE = "automation/areas/opstend";
const WAIT = "automation/own-update-wait";

/** Who approves OpsTend's own update and how old a release must be: the same two settings
 * as under Settings, Automation. */
function OwnRules() {
  const { entries, reload } = useSettings();
  return entries?.has(RULE) ? <OwnRuleFields entries={entries} reload={reload} /> : null;
}

function OwnRuleFields({ entries, reload }: { entries: Map<string, Entry>; reload: () => unknown }) {
  const t = useT();
  const blocked = useIsland();
  const admin = useCan("admin");
  const locked: string | false = blocked ?? (!admin && t("Only an administrator can change this."));
  const draft = useDraft(entries, reload);
  return (
    <>
      <Described draft={draft} id={RULE} under={t("What OpsTend may do on its own")} look="chips" disabled={locked} />
      <Described draft={draft} id={WAIT} disabled={locked} />
      <Band id="updates/opstend/band" draft={draft} save={() => draft.save()} />
    </>
  );
}

/** The newest OpsTend release, and what each node runs. */
function OwnReleases({ own, canAct, reload }: { own: Own; canAct: boolean; reload: () => void }) {
  const t = useT();
  const lang = useLang();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function check(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/updates/check");
      reload();
      setBusy(false);
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      setBusy(false);
      return { ok: false, reason };
    }
  }
  async function dismiss(): Promise<ActionResult> {
    try {
      await api.post("/api/updates/major/dismiss");
      reload();
      return { ok: true };
    } catch (e) {
      return { ok: false, reason: String((e as Error).message) };
    }
  }
  const lag = useLagSentence(own.lag);
  const tn = useTn();
  const failed = error ?? (own.error ? t("The releases could not be read: {error}", { error: own.error }) : null);
  return (
    <Section id="updates/opstend" name="OpsTend" sub={own.checked_at ? t("Looked for a new release {when}.", { when: when(own.checked_at, lang) }) : t("Not looked for a new release yet.")}
      action={canAct && own.checking ? <Button id="updates/opstend/check" name={t("Check now")} icon="refresh" small effect="change" call="POST /api/updates/check" busy={busy} onPress={check} /> : undefined}>
      <div className="stack">
        {failed && <Note id="updates/opstend/error" alert>{failed}</Note>}
        {own.major && (
          <div className="row">
            <Note id="updates/opstend/major">{t("OpsTend {version} is out. It is a new major version: OpsTend does not install it by itself.", { version: own.major })}</Note>
            <Link id="updates/opstend/major/notes" name={t("Release notes")} href={own.major_url ?? ""} small look="plain" />
            {canAct && <Button id="updates/opstend/major/dismiss" name={t("Dismiss")} small effect="change" call="POST /api/updates/major/dismiss" onPress={dismiss} />}
          </div>
        )}
        {own.latest && <Text id="updates/opstend/latest" name={t("Newest release")} value={own.latest}>{t("Newest release: {version}", { version: own.latest })}</Text>}
        <div className="row small muted">{Object.entries(own.versions).map(([node, version]) => <span key={node}>{node}: <span className="mono">{version || "–"}</span></span>)}</div>
        {lag && <Text id="updates/opstend/lag" name={t("Releases of OpsTend")} value={lag}>{lag}</Text>}
        {own.proposed && <Text id="updates/opstend/proposed" name={t("Proposed release")} value={own.proposed}>
          {own.wait_days
            ? tn("Proposed: {version}. A release must have been out for {count} day first.", "Proposed: {version}. A release must have been out for {count} days first.", own.wait_days, { version: own.proposed, count: own.wait_days })
            : t("Proposed: {version}.", { version: own.proposed })}
        </Text>}
        {own.skipped && <Text id="updates/opstend/skipped" name={t("Not proposed again")} value={own.skipped}>{t("{version} was turned down or did not work: OpsTend proposes it no more, only a newer release. A rollout you prepare yourself still takes the newest release.", { version: own.skipped })}</Text>}
        {own.checking && <OwnRules />}
      </div>
    </Section>
  );
}
