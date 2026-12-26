// What OpsTend does by itself: the kill switch first, then the three ready-made rules, then
// each rule. A change is a draft; one job puts the page's changes forward.
import { useState } from "react";
import { api } from "../../api";
import { SystemApprovals } from "../../components/SystemApprovals";
import { Button, Section, Setting, State, Text } from "../../elements";
import { useCan, useIsland, useLang, useT } from "../../lib";
import { Loading } from "../../components/Loading";
import { Band } from "./Band";
import { Described } from "./Described";
import { useDraft, useSettings, type Draft, type Entry } from "./draft";

// EPSS probabilities offered as a threshold; a value set through the API is offered too.
const EPSS_STEPS = [0.01, 0.05, 0.1, 0.2, 0.5];
const AREAS = "automation/areas/";

export function Automation() {
  const t = useT();
  const { entries, error, reload } = useSettings();
  if (error) return <Text id="automation/not-loaded" name={t("Problem")} value={error}><div className="banner warn" role="alert">{error}</div></Text>;
  return entries ? <Rules entries={entries} reload={reload} /> : <Loading />;
}

function Rules({ entries, reload }: { entries: Map<string, Entry>; reload: () => unknown }) {
  const t = useT();
  const lang = useLang();
  const blocked = useIsland();
  const admin = useCan("admin");
  // Cut off from the cluster, the rules stay as they were replicated last.
  const locked: string | false = blocked ?? (!admin && t("Only an administrator can change this."));
  const draft = useDraft(entries, reload);
  const days = Array.from({ length: 7 }, (_, i) => new Intl.DateTimeFormat(lang, { weekday: "short" }).format(new Date(2024, 0, 1 + i))); // 1 January 2024 was a Monday
  const dayOptions = (entries.get("automation/window/days")?.limits.options ?? []).map((o, i) => ({ value: String(o.value), name: days[i] }));
  const percent = new Intl.NumberFormat(lang, { style: "percent", maximumFractionDigits: 1 });
  const likelihood = draft.value("automation/security/likelihood") as number | null;
  const steps = [...new Set([...EPSS_STEPS, ...(likelihood != null ? [Number(likelihood)] : [])])].sort((a, b) => a - b);
  const timing = draft.value("automation/security/timing");
  const areas = [...entries.keys()].filter((id) => id.startsWith(AREAS));
  const field = (id: string, under: string, extra: Partial<Parameters<typeof Described>[0]> = {}) =>
    <Described draft={draft} id={id} under={under} disabled={locked} {...extra} />;
  const sentences: Record<string, string> = {
    at_once: t("Every security update runs when it is found, without waiting for the maintenance window."),
    exploited_at_once: t("Fixes of flaws that are known to be exploited run at once; the others wait for the maintenance window."),
    in_window: t("Every security update waits for the maintenance window, even fixes of flaws that are known to be exploited."),
  };
  const risk = t("Risk: a flaw that attackers already use stays open until the next maintenance window, with a weekly window up to seven days. An application that the internet reaches and that has such a flaw still loses its public access at once: that is protection, not an update, and does not depend on this setting.");
  const reboot = timing === "at_once"
    ? t("A reboot that a security update needs is proposed at once as well, unless it would leave too few controllers to decide; then it waits for the maintenance window.")
    : t("A reboot that a security update needs is proposed for the maintenance window.");
  const maintenance = t("Maintenance window");
  const limits = t("Loop limits");
  const security = t("Security updates");
  const own = t("What OpsTend may do on its own");
  const onlyThen = t("Reboots and updates start only here – except for acute risk.");
  const howOften = t("How often OpsTend may touch the same target before it asks you.");

  return (
    <div className="settings-automation">
      {blocked && <Text id="automation/cut-off" name={t("Cut off from the cluster")} value={blocked}><div className="banner" role="note">{blocked}</div></Text>}
      <KillSwitch entry={entries.get("automation/kill-switch")!} draft={draft} locked={locked} />
      <Presets draft={draft} locked={locked} reload={reload} />
      <Section id="automation/areas" name={own}>
        <div className="settings-rows">{areas.map((id) => <div key={id}>{field(id, own, { look: "chips" })}</div>)}</div>
      </Section>
      <div className="grid cols-2">
        <Section id="automation/window" name={maintenance} sub={onlyThen}>
          {field("automation/window/name", maintenance)}
          {field("automation/window/days", maintenance, { options: dayOptions })}
          {field("automation/window/start", maintenance)}
          {field("automation/window/duration", maintenance, { said: onlyThen })}
          {field("automation/window/time-zone", maintenance)}
          {field("automation/own-update-wait", "")}
        </Section>
        <Section id="automation/security" name={security} data-testid="security-updates">
          {field("automation/security/timing", security, { look: "list", field: "security-timing", options: (entries.get("automation/security/timing")?.limits.options ?? []).map((o) => ({ value: String(o.value), name: o.label, help: sentences[String(o.value)] })) })}
          {timing === "in_window" && <Text id="automation/security/risk" name={t("Risk")} value={risk}><div className="banner warn small" role="note">{risk}</div></Text>}
          {timing === "exploited_at_once" && <>
            {field("automation/security/severity", security, { field: "security-min-severity" })}
            {field("automation/security/likelihood", security, { field: "security-min-epss", options: [{ value: "", name: t("Off") }, ...steps.map((x) => ({ value: String(x), name: t("{chance} chance of being exploited soon", { chance: percent.format(x) }) }))] })}
          </>}
          <Text id="automation/security/reboot" name={t("Reboots")} value={reboot} quiet>{reboot}</Text>
        </Section>
        <Section id="automation/limits" name={limits} sub={howOften}>
          {field("automation/limits/changes", limits, { said: howOften })}
          {field("automation/limits/minutes", limits, { said: howOften })}
          {field("automation/limits/cooldown", limits, { said: howOften })}
        </Section>
        <Section id="automation/safety" name={t("Backups and interruptions")}>
          {field("automation/backup-first", "")}
          {field("automation/cut-off-backups", "")}
        </Section>
      </div>
      <Band id="automation/band" draft={draft} save={() => draft.save()} />
    </div>
  );
}

/** On at once when a person presses it, so nothing waits for an approval while something goes
 * wrong; off is a change like any other. Zorec does not press the one that stops at once. */
function KillSwitch({ entry, draft, locked }: { entry: Entry; draft: Draft; locked: string | false }) {
  const t = useT();
  const paused = draft.holds(entry.id) === true;
  const put = (on: boolean) => draft.send({ [entry.id]: on });
  return (
    <Section id="automation/switch" name={entry.name} state={paused ? "warning" : "ok"}>
      <Setting id={entry.id} name={t("Automation")} type="read" value={paused ? t("Automation is paused") : t("Automation is active")} help={entry.help}>
        {paused
          ? <Button id={`${entry.id}/resume`} name={t("Resume automation")} effect="change" disabled={locked} onPress={() => put(false)} />
          : <Button id={`${entry.id}/pause`} name={t("Pause automation now")} effect="change" by="person" call="POST /api/settings/changes" look="danger" disabled={locked} onPress={() => put(true)} />}
      </Setting>
    </Section>
  );
}

const PRESETS = ["careful", "balanced", "full"] as const;

function Presets({ draft, locked, reload }: { draft: Draft; locked: string | false; reload: () => unknown }) {
  const t = useT();
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState(false);
  const words = {
    careful: [t("Careful"), t("OpsTend prepares everything and waits for you, also before it sets up the system services for secrets and vulnerability data. Only expired sandboxes are removed."), "eye"],
    balanced: [t("Balanced"), t("Self-healing, security patches and backups run on their own. Everything else waits for you."), "shield"],
    full: [t("Full automation"), t("Everything runs on its own within the maintenance window, budgets and the kill switch. Zorec may act on its own."), "spark"],
  } as const;
  const levels = [...draft.entries.keys()].filter((id) => id.startsWith(AREAS)).map((id) => [id.slice(AREAS.length), draft.holds(id)] as const);
  const chosen = levels.every(([, v]) => v === "auto") ? "full"
    : levels.every(([k, v]) => v === (k === "sandbox" ? "auto" : "propose")) ? "careful"
      : draft.holds(`${AREAS}patch`) === "auto" && draft.holds(`${AREAS}upgrade`) === "propose" ? "balanced" : null;
  // A fleet on full automation since before OpsTend proposed its own update is still asked.
  const fullButOwn = chosen === null && levels.every(([k, v]) => k === "opstend" || v === "auto");
  const stillAsked = t("Full automation, except for updates of OpsTend itself: you approve those. Press “Full automation” again to let them run by themselves too.");

  // The preset answers with a job too: the preview asks, and it holds once the job has run.
  async function apply(preset: string) {
    setProblem("");
    setDone(false);
    try {
      await api.post("/api/policy/preset", { preset });
      setDone(true);
    } catch (e) {
      setProblem((e as Error).message);
    }
    reload();
  }

  return (
    <Section id="automation/presets" name={t("Ready-made rules")}>
      <div className="settings-presets">
        {PRESETS.map((id) => {
          const [title, text, icon] = words[id];
          return (
            <Button key={id} id={`automation/presets/${id}`} name={title} effect="change" icon={icon} disabled={locked} pressed={chosen === id}
              // The preview asks; whoever pressed, also Zorec, is told that it waits there.
              onPress={async () => { void apply(id); return { ok: true, waits: "confirmation" }; }}>
              <span className="settings-preset"><b>{title}</b><span className="small">{text}</span></span>
            </Button>
          );
        })}
      </div>
      {fullButOwn && <Text id="automation/presets/own-asked" name={t("Ready-made rules")} value={stillAsked}><div className="banner small" role="note">{stillAsked}</div></Text>}
      {done && <State tone="ok">{t("Saved")}</State>}
      {problem && <Text id="automation/presets/why" name={t("Why nothing changed")} value={problem}><div className="banner warn small" role="alert">{problem}</div></Text>}
      {chosen === "careful" && <SystemApprovals always />}
    </Section>
  );
}
