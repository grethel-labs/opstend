// What a person decides for one Linux machine: what installs by itself, and whether it routes.
// Both are drafts; one band at the bottom puts them forward as one job, whose preview shows what
// changes. Nothing holds before a person approved it.
import { useEffect, useRef, useState } from "react";
import { api, type Job } from "../../api";
import { useJobFlow } from "../../components/ui";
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
  const [chosen, setChosen] = useState<Mode | undefined>(mode?.chosen);
  const [router, setRouter] = useState(routes);
  const [waits, setWaits] = useState(false); // the preview was closed, the job waits
  const sent = useRef<{ approved: boolean } | null>(null);
  const flow = useJobFlow(() => {
    if (sent.current) sent.current.approved = true;
    return window.location.hash.slice(1); // stay on the host
  });
  useEffect(() => setChosen(mode?.chosen), [mode?.chosen]);
  useEffect(() => setRouter(routes), [routes]);

  const names: Record<Mode, string> = {
    auto: t("Automatic"), security: t("Security updates by themselves"),
    all: t("All updates by themselves"), manual: t("Only when I start them"),
  };
  const word = (c: Mode) => (c === "auto" && mode ? `${names.auto}: ${names[mode.default]}` : names[c]);
  const showRouter = linux && isAdmin && !!sources;
  // The list of settings knows whether this machine can be a router at all: only one that
  // OpsTend manages can. Without that the whole job would be refused.
  const { data: settable } = useData<{ id: string }[]>(showRouter ? "/api/settings/index" : null);
  const canRoute = routes || !!settable?.some((s) => s.id === `hosts/${hostId}/router`);
  const modeChanged = !!mode && !!chosen && chosen !== mode.chosen;
  const routerChanged = showRouter && canRoute && router !== routes;
  const changes = [
    ...(modeChanged ? [`${t("Installs by itself in the maintenance window")}: ${word(chosen!)}`] : []),
    ...(routerChanged ? [`${t("This machine routes between networks")}: ${router ? t("on") : t("off")}`] : []),
  ];
  const save = async (): Promise<ActionResult> => {
    setWaits(false);
    const result = await flow.start(() => api.post<Job>("/api/settings/changes", {
      changes: {
        ...(modeChanged ? { [`hosts/${hostId}/updates`]: chosen } : {}),
        ...(routerChanged ? { [`hosts/${hostId}/router`]: router } : {}),
      },
    }));
    sent.current = result.ok ? { approved: false } : null;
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
              disabled={!isAdmin && t("Only an administrator can switch this on.")} onChange={(value) => setChosen(value as Mode)}
              options={(mode.knows_security ? ["auto", "security", "all", "manual"] as const : ["auto", "all", "manual"] as const).map((value) => ({ value, name: word(value) }))} />
            <Text id="host/update-rule/why" name={t("Update rule")} quiet>{mode.why}</Text>
            {mode.problem && <div className="banner warn small" data-testid="update-security-problem">{mode.problem}</div>}
            {mode.way_back && <span className="muted" data-testid="update-way-back">{mode.way_back}</span>}
          </div>
        </Section>
      )}
      {showRouter && (
        <Section id="host/router" name={t("Router")} sub={t("If this machine routes between your networks, OpsTend shows them with their clients and can block traffic between them.")}>
          <Switch id="host/router/on" name={t("This machine routes between networks")} field="router" on={router} onChange={setRouter}
            disabled={!canRoute && !!settable && t("Only a Linux machine OpsTend manages can be a router.")} />
        </Section>
      )}
      {waits && <div className="banner warn" role="alert">{t("Not changed yet: the job waits under Jobs.")}</div>}
      <SaveBand id="host/rules/band" changes={changes.length} save={t("Save")} busy={flow.busy}
        onDiscard={() => { setChosen(mode?.chosen); setRouter(routes); setWaits(false); }} onSave={save}
        details={<ul className="small">{changes.map((c) => <li key={c}>{c}</li>)}</ul>} />
      {flow.dialog}
    </>
  );
}
