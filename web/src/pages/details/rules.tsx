// What a person decides for one Linux machine: what installs by itself, and whether it routes.
// Both are drafts; one band at the bottom puts them forward and a person confirms.
import { useEffect, useState } from "react";
import { api } from "../../api";
import { Choice, SaveBand, Section, Switch, Text } from "../../elements";
import { useT } from "../../lib";
import { useSources } from "../NetworkSources";
import { useConfirm } from "../../shop/Confirm";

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
  const confirm = useConfirm("host/rules/confirm");
  useEffect(() => setChosen(mode?.chosen), [mode?.chosen]);
  useEffect(() => setRouter(routes), [routes]);

  const names: Record<Mode, string> = {
    auto: t("Automatic"), security: t("Security updates by themselves"),
    all: t("All updates by themselves"), manual: t("Only when I start them"),
  };
  const word = (c: Mode) => (c === "auto" && mode ? `${names.auto}: ${names[mode.default]}` : names[c]);
  const showRouter = linux && isAdmin && !!sources;
  const modeChanged = !!mode && !!chosen && chosen !== mode.chosen;
  const routerChanged = showRouter && router !== routes;
  const changes = [
    ...(modeChanged ? [`${t("Installs by itself in the maintenance window")}: ${word(chosen!)}`] : []),
    ...(routerChanged ? [`${t("This machine routes between networks")}: ${router ? t("on") : t("off")}`] : []),
  ];
  const save = async () => {
    try {
      if (modeChanged) await api.put(`/api/hosts/${encodeURIComponent(hostId)}/update-mode`, { updates: chosen });
      if (routerChanged) await api.put("/api/network/modules/router", { host_id: hostId, enabled: router });
    } finally {
      // Also after a failure: the first may be in force although the second is not.
      onSaved();
      reload();
    }
  };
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
          <Switch id="host/router/on" name={t("This machine routes between networks")} field="router" on={router} onChange={setRouter} />
        </Section>
      )}
      <SaveBand id="host/rules/band" changes={changes.length} save={t("Save")}
        onDiscard={() => { setChosen(mode?.chosen); setRouter(routes); }}
        onSave={() => confirm.ask({ title: t("Save the changes?"), yes: t("Save"), run: save, say: <ul>{changes.map((c) => <li key={c}>{c}</li>)}</ul> })}
        details={<ul className="small">{changes.map((c) => <li key={c}>{c}</li>)}</ul>} />
      {confirm.dialog}
    </>
  );
}
