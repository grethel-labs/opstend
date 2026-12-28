import { useState } from "react";
import { api } from "../api";
import { SourceSettings } from "../components/SourceSettings";
import { SoftwareDiscovery } from "../components/SoftwareDiscovery";
import { HealthPill } from "../components/Pill";
import { Loading } from "../components/Loading";
import { Button, Field, Link, List, SaveBand, Section, Switch, type ActionResult, Waits } from "../elements";
import { useCan, useData, useLang, useT, when } from "../lib";
import { AddSoftware } from "../pages/AddSoftware";
import { SystemServices } from "../pages/SystemServices";
import { VulnerabilityData } from "../pages/VulnerabilityData";
import type { Service } from "../api";
import { shopPath } from "./routes";
import "./shop.css";

function Head({ title, sub }: { title: string; sub?: string }) {
  const t = useT();
  return (
    <div className="page-head">
      <div>
        <div className="eyebrow"><Link id="side/back" name={t("Applications")} to={shopPath()} look="text" /></div>
        <h1>{title}</h1>
        {sub && <p className="muted">{sub}</p>}
      </div>
    </div>
  );
}

/** How often OpsTend looks by itself: 1 to 24 hours, or only when a person asks. Administrators only, like the API. */
function LookSchedule() {
  const t = useT();
  const { data, reload, waiting } = useData<{ interval_hours: number | null }>("/api/catalog/look", []);
  const [hours, setHours] = useState<string | null>(null);
  const [manual, setManual] = useState<boolean | null>(null);
  const [state, setState] = useState<"" | "saved" | string>("");
  if (!data) return <Waits on={waiting} />;
  const onlyOnAsk = manual ?? data.interval_hours === null;
  const shown = hours ?? String(data.interval_hours ?? 6);
  const n = Number(shown);
  const valid = onlyOnAsk || (Number.isInteger(n) && n >= 1 && n <= 24);
  const changed = (manual !== null && manual !== (data.interval_hours === null) ? 1 : 0)
    + (!onlyOnAsk && hours !== null && hours !== String(data.interval_hours ?? 6) ? 1 : 0);
  async function save(): Promise<ActionResult> {
    setState("");
    try {
      await api.put("/api/catalog/look", { interval_hours: onlyOnAsk ? null : n });
      setState("saved"); setHours(null); setManual(null); reload();
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setState(reason);
      return { ok: false, reason };
    }
  }
  return (
    <div className="stack look-schedule" data-testid="look-schedule">
      <h3>{t("How often to look")}</h3>
      <Switch id="schedule/manual" name={t("Only when I ask")} on={onlyOnAsk} onChange={(yes) => { setState(""); setManual(yes); }} />
      <Field id="schedule/hours" name={t("Look every")} help={t("hours (1 to 24)")} type="number" min={1} max={24} step={1} value={shown} disabled={onlyOnAsk && t("Only when I ask")} problem={valid ? undefined : t("hours (1 to 24)")} onChange={(v) => { setState(""); setHours(v); }} />
      {state === "saved" && changed === 0 && <span className="small" role="status">{t("Saved.")}</span>}
      <SaveBand id="schedule/band" changes={changed} values={[hours, manual]} save={t("Save")} onSave={valid ? save : undefined} onDiscard={() => { setHours(null); setManual(null); setState(""); }}
        status={state && state !== "saved" && changed > 0 ? <span className="banner warn small">{state}</span> : undefined} />
    </div>
  );
}

/** The catalog sources: when they were looked at, what could not be checked, and their settings. */
export function SourcesPage() {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const { data, reload, waiting: unread } = useData<{ checked_at: string | null; gaps: { source: string; subject: string; text: string; until?: string | null; kept_since?: string | null }[]; looking: boolean }>("/api/catalog/published", []);
  const { data: shop, waiting: unplanned } = useData<{ interval_hours: number | null; next_check_at: string | null }>("/api/apps/overview", []);
  const [error, setError] = useState("");
  async function look(): Promise<ActionResult> {
    setError("");
    try { await api.post("/api/catalog/published/look"); reload(); return { ok: true }; } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <>
      <Head title={t("Sources")} sub={t("Where OpsTend looks for new services and versions. Nothing is installed from them without your approval.")} />
      {/* Its heading says when it looked: longer once known. */}
      <Waits on={unread || unplanned} />
      <Section id="look" name={t("Look")} sub={!data?.checked_at ? t("Not looked yet.")
        : shop && shop.interval_hours === null ? t("Looked {time} · looks only when you ask", { time: when(data.checked_at, lang) })
        : shop?.next_check_at ? t("Looked {time} · next look at {at}", { time: when(data.checked_at, lang), at: new Date(shop.next_check_at).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" }) })
        : t("Looked {time}", { time: when(data.checked_at, lang) })}
        action={canAct ? <Button id="look/now" name={data?.looking ? t("Looking …") : t("Look now")} small effect="change" call="POST /api/catalog/published/look" disabled={data?.looking ? t("Looking …") : false}
          onPress={look} /> : undefined}>
        {error && <p className="banner warn">{error}</p>}
        {data && data.gaps.length > 0 && (
          <details className="small" open>
            <summary>{t("What could not be checked ({count})", { count: data.gaps.length })}</summary>
            <ul>{data.gaps.map((gap, i) => <li key={i}>{gap.source}{gap.subject ? ` · ${gap.subject}` : ""}: {gap.text}
              {gap.until && ` ${t("The limit ends {time}.", { time: when(gap.until, lang) })}`}
              {gap.kept_since && ` ${t("What was found {time} is still shown.", { time: when(gap.kept_since, lang) })}`}</li>)}</ul>
          </details>
        )}
        {isAdmin && <LookSchedule />}
        <SourceSettings open />
      </Section>
    </>
  );
}

/** System services (slots), the vulnerability data and the core services OpsTend runs itself. */
export function SystemPage() {
  const t = useT();
  const { data: services } = useData<Service[]>("/api/services");
  const core = (services ?? []).filter((s) => s.core);
  return (
    <>
      <Head title={t("System services")} />
      <SystemServices />
      <VulnerabilityData />
      {!services ? <Loading /> : core.length > 0 && (
        <Section id="core" name={t("Core services")} sub={t("Run by OpsTend itself")} flush>
          <List id="core/list" name={t("Core services")} items={core} idOf={(x) => x.id} nameOf={(x) => x.name}>
            {(x) => (
              <div className="instance role-system">
                <div className="row between"><b>{x.name}</b><HealthPill health={x.health} /></div>
                <span className="small muted">{x.description} · {x.host_name ?? "–"}</span>
              </div>
            )}
          </List>
        </Section>
      )}
    </>
  );
}

/** Adding software: the page of today, and `?tab=compare` for the comparison of software. */
export function AddPage({ compare }: { compare: boolean }) {
  const t = useT();
  if (compare) {
    return (
      <>
        <Head title={t("Compare software")} />
        <SoftwareDiscovery />
        <p className="small"><Link id="compare/add" name={t("Add any software")} to={shopPath("/add")} look="text" /></p>
      </>
    );
  }
  return (
    <>
      <AddSoftware />
      <p className="small"><Link id="add/compare" name={t("Compare software")} to={shopPath("/add?tab=compare")} look="text" /></p>
    </>
  );
}

