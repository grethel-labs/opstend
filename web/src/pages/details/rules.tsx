// What a person decides for one Linux machine: what installs by itself, whether passwords stay
// for SSH, and whether it routes. All are drafts; one band at the bottom puts them forward as one job, whose preview shows what
// changes. Nothing holds before a person approved it.
import { useEffect, useRef, useState } from "react";
import { api, type Job } from "../../api";
import { useJobFlow } from "../../components/jobFlow";
import { Choice, SaveBand, Section, Switch, Text, type ActionResult } from "../../elements";
import { useData, useT } from "../../lib";
import { useSources } from "../NetworkSources";

export type Mode = "auto" | "security" | "all" | "manual";
export type UpdateMode = { chosen: Mode; effective: Mode; default: Mode; knows_security: boolean; manager: string; why: string; problem?: string; way_back?: string };

export function HostRules({ hostId, mode, isAdmin, linux, onSaved }: {
  hostId: string; mode: UpdateMode | null; isAdmin: boolean; linux: boolean; onSaved: () => void;
}) {
  const t = useT();
  const { data: sources, reload } = useSources();
  const routes = sources?.some((m) => m.type === "linux-router" && m.host_id === hostId) ?? false;
  // A draft is what the person chose and the server does not hold yet; null shows what it holds.
  const [modeDraft, setModeDraft] = useState<Mode | null>(null);
  const [routerDraft, setRouterDraft] = useState<boolean | null>(null);
  const chosen = modeDraft ?? mode?.chosen;
  const router = routerDraft ?? routes;
  // An approved job changes what the server holds before the page has it. Until then, choosing
  // the old value again is a change, not an undo.
  const awaited = useRef({ mode: false, router: false, keep: false });
  // The list of settings says which settings this machine has, and what they hold.
  const { data: settable } = useData<{ id: string; value?: unknown }[]>(linux ? "/api/settings/index" : null);
  const passwords = settable?.find((s) => s.id === `hosts/${hostId}/keep_passwords`);
  const [keepDraft, setKeepDraft] = useState<boolean | null>(null);
  const [waits, setWaits] = useState(false); // the preview was closed, the job waits
  const sent = useRef<{ approved: boolean; mode: boolean; router: boolean; keep: boolean } | null>(null);
  const flow = useJobFlow(() => {
    if (sent.current) {
      sent.current.approved = true;
      awaited.current = { mode: sent.current.mode, router: sent.current.router, keep: sent.current.keep };
    }
    return window.location.hash.slice(1); // stay on the host
  });
  // What arrives settles a draft that says the same, and leaves every other one.
  useEffect(() => {
    awaited.current.mode = false;
    setModeDraft((draft) => (draft === mode?.chosen ? null : draft));
  }, [mode?.chosen]);
  useEffect(() => {
    awaited.current.router = false;
    setRouterDraft((draft) => (draft === routes ? null : draft));
  }, [routes]);
  const kept = !!passwords?.value;
  const keep = keepDraft ?? kept;
  useEffect(() => {
    awaited.current.keep = false;
    setKeepDraft((draft) => (draft === kept ? null : draft));
  }, [kept]);

  const names: Record<Mode, string> = {
    auto: t("Automatic"), security: t("Security updates by themselves"),
    all: t("All updates by themselves"), manual: t("Only when I start them"),
  };
  const word = (c: Mode) => (c === "auto" && mode ? `${names.auto}: ${names[mode.default]}` : names[c]);
  const showRouter = linux && isAdmin && !!sources;
  // The list of settings knows whether this machine can be a router at all: only one that
  // OpsTend manages can. Without that the whole job would be refused.
  const canRoute = routes || !!settable?.some((s) => s.id === `hosts/${hostId}/router`);
  const modeChanged = !!mode && !!chosen && chosen !== mode.chosen;
  const routerChanged = showRouter && canRoute && router !== routes;
  const keepChanged = !!passwords && keep !== kept;
  const changes = [
    ...(modeChanged ? [`${t("Installs by itself in the maintenance window")}: ${word(chosen!)}`] : []),
    ...(routerChanged ? [`${t("This machine routes between networks")}: ${router ? t("on") : t("off")}`] : []),
    ...(keepChanged ? [`${t("Keep sign-in with passwords over SSH")}: ${keep ? t("on") : t("off")}`] : []),
  ];
  const save = async (): Promise<ActionResult> => {
    setWaits(false);
    const result = await flow.start(() => api.post<Job>("/api/settings/changes", {
      changes: {
        ...(modeChanged ? { [`hosts/${hostId}/updates`]: chosen } : {}),
        ...(routerChanged ? { [`hosts/${hostId}/router`]: router } : {}),
        ...(keepChanged ? { [`hosts/${hostId}/keep_passwords`]: keep } : {}),
      },
    }));
    sent.current = result.ok ? { approved: false, mode: modeChanged, router: routerChanged, keep: keepChanged } : null;
    return result;
  };
  useEffect(() => {
    const now = sent.current;
    if (flow.open || !now) return;
    sent.current = null;
    setWaits(!now.approved);
    onSaved();
    reload();
  }, [flow.open]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <>
      {mode && (
        <Section id="host/update-rule" name={t("Update rule")} data-testid="update-mode">
          <div className="stack small">
            <Choice id="host/update-rule/mode" name={t("Installs by itself in the maintenance window")} field="update-mode" value={chosen ?? mode.chosen}
              disabled={!isAdmin && t("Only an administrator can switch this on.")} onChange={(value) => setModeDraft(value === mode.chosen && !awaited.current.mode ? null : (value as Mode))}
              options={(mode.knows_security ? ["auto", "security", "all", "manual"] as const : ["auto", "all", "manual"] as const).map((value) => ({ value, name: word(value) }))} />
            <Text id="host/update-rule/why" name={t("Update rule")} quiet>{mode.why}</Text>
            {mode.problem && <div className="banner warn small" data-testid="update-security-problem">{mode.problem}</div>}
            {mode.way_back && <span className="muted" data-testid="update-way-back">{mode.way_back}</span>}
          </div>
        </Section>
      )}
      {showRouter && (
        <Section id="host/router" name={t("Router")} sub={t("If this machine routes between your networks, OpsTend shows them with their clients and can block traffic between them.")}>
          <Switch id="host/router/on" name={t("This machine routes between networks")} field="router" on={router} onChange={(on) => setRouterDraft(on === routes && !awaited.current.router ? null : on)}
            disabled={!canRoute && !!settable && t("Only a Linux machine OpsTend manages can be a router.")} />
        </Section>
      )}
      {passwords && (
        <Section id="host/ssh" name={t("Sign-in over SSH")} sub={t("OpsTend then does not offer to allow only SSH keys on this machine. Switching this changes nothing on the machine.")}>
          <Switch id="host/ssh/keep-passwords" name={t("Keep sign-in with passwords over SSH")} field="keep-passwords" on={keep}
            onChange={(on) => setKeepDraft(on === kept && !awaited.current.keep ? null : on)}
            disabled={!isAdmin && t("Only an administrator can switch this on.")} />
        </Section>
      )}
      {waits && <div className="banner warn" role="alert">{t("Not changed yet: the job waits under Jobs.")}</div>}
      <SaveBand id="host/rules/band" changes={changes.length} values={changes} save={t("Save")} busy={flow.busy}
        onDiscard={() => { setModeDraft(null); setRouterDraft(null); setKeepDraft(null); setWaits(false); }} onSave={save}
        details={<ul className="small">{changes.map((c) => <li key={c}>{c}</li>)}</ul>} />
      {flow.dialog}
    </>
  );
}
