import { useState } from "react";
import { api } from "../api";
import { SourceSettings } from "../components/SourceSettings";
import { SoftwareDiscovery } from "../components/SoftwareDiscovery";
import { Card, HealthPill, Loading } from "../components/ui";
import { href, useCan, useData, useLang, useT, when } from "../lib";
import { AddSoftware } from "../pages/AddSoftware";
import { SystemServices } from "../pages/SystemServices";
import { VulnerabilityData } from "../pages/VulnerabilityData";
import type { Service } from "../api";
import { shopPath } from "./routes";

function Head({ title, sub }: { title: string; sub?: string }) {
  const t = useT();
  return (
    <div className="page-head">
      <div>
        <div className="eyebrow"><a href={href(shopPath())}>{t("Applications")}</a></div>
        <h1>{title}</h1>
        {sub && <p className="muted">{sub}</p>}
      </div>
    </div>
  );
}

/** How often OpsTend looks by itself: 1 to 24 hours, or only when a person asks. Administrators only, like the API. */
function LookSchedule() {
  const t = useT();
  const { data, reload } = useData<{ interval_hours: number | null }>("/api/catalog/look", []);
  const [hours, setHours] = useState<string | null>(null);
  const [manual, setManual] = useState<boolean | null>(null);
  const [state, setState] = useState<"" | "saved" | string>("");
  if (!data) return null;
  const onlyOnAsk = manual ?? data.interval_hours === null;
  const shown = hours ?? String(data.interval_hours ?? 6);
  const n = Number(shown);
  const valid = onlyOnAsk || (Number.isInteger(n) && n >= 1 && n <= 24);
  async function save() {
    setState("");
    try {
      await api.put("/api/catalog/look", { interval_hours: onlyOnAsk ? null : n });
      setState("saved"); setHours(null); setManual(null); reload();
    } catch (e) { setState((e as Error).message); }
  }
  return (
    <div className="stack look-schedule" data-testid="look-schedule">
      <h3>{t("How often to look")}</h3>
      <label className="row"><input type="checkbox" checked={onlyOnAsk} onChange={(e) => setManual(e.target.checked)} /> {t("Only when I ask")}</label>
      <label className="row">{t("Look every")} <input className="field" type="number" min={1} max={24} step={1} style={{ width: "5em" }} value={shown} disabled={onlyOnAsk} aria-invalid={!valid} onChange={(e) => setHours(e.target.value)} /> {t("hours (1 to 24)")}</label>
      <div className="row">
        <button className="btn small" disabled={!valid} onClick={() => void save()}>{t("Save")}</button>
        {state === "saved" && <span className="small" role="status">{t("Saved.")}</span>}
        {state && state !== "saved" && <span className="banner warn small">{state}</span>}
      </div>
    </div>
  );
}

/** The catalog sources: when they were looked at, what could not be checked, and their settings. */
export function SourcesPage() {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const { data, reload } = useData<{ checked_at: string | null; gaps: { source: string; subject: string; text: string }[]; looking: boolean }>("/api/catalog/published", []);
  const { data: shop } = useData<{ interval_hours: number | null; next_check_at: string | null }>("/api/apps/overview", []);
  const [error, setError] = useState("");
  async function look() {
    setError("");
    try { await api.post("/api/catalog/published/look"); reload(); } catch (e) { setError((e as Error).message); }
  }
  return (
    <>
      <Head title={t("Sources")} sub={t("Where OpsTend looks for new services and versions. Nothing is installed from them without your approval.")} />
      <Card title={t("Look")} sub={!data?.checked_at ? t("Not looked yet.")
        : shop && shop.interval_hours === null ? t("Looked {time} · looks only when you ask", { time: when(data.checked_at, lang) })
        : shop?.next_check_at ? t("Looked {time} · next look at {at}", { time: when(data.checked_at, lang), at: new Date(shop.next_check_at).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" }) })
        : t("Looked {time}", { time: when(data.checked_at, lang) })}
        action={canAct ? <button className="btn small" disabled={data?.looking} onClick={() => void look()}>{data?.looking ? t("Looking …") : t("Look now")}</button> : undefined}>
        {error && <p className="banner warn">{error}</p>}
        {data && data.gaps.length > 0 && (
          <details className="small" open>
            <summary>{t("What could not be checked ({count})", { count: data.gaps.length })}</summary>
            <ul>{data.gaps.map((gap, i) => <li key={i}>{gap.source}{gap.subject ? ` · ${gap.subject}` : ""}: {gap.text}</li>)}</ul>
          </details>
        )}
        {isAdmin && <LookSchedule />}
        <SourceSettings open />
      </Card>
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
        <Card title={t("Core services")} sub={t("Run by OpsTend itself")} flush>
          <div className="table-wrap" tabIndex={0}><table><tbody>{core.map((s) => (
            <tr key={s.id} className="role-system"><td><b>{s.name}</b><span className="sub">{s.description}</span></td><td>{s.host_name ?? "–"}</td><td><HealthPill health={s.health} /></td></tr>
          ))}</tbody></table></div>
        </Card>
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
        <p className="small"><a href={href(shopPath("/add"))}>{t("Add any software")}</a></p>
      </>
    );
  }
  return (
    <>
      <AddSoftware />
      <p className="small"><a href={href(shopPath("/add?tab=compare"))}>{t("Compare software")}</a></p>
    </>
  );
}

