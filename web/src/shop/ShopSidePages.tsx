import { useState } from "react";
import { api } from "../api";
import { SourceSettings } from "../components/PublishedServices";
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

/** The catalog sources: when they were looked at, what could not be checked, and their settings. */
export function SourcesPage() {
  const t = useT();
  const lang = useLang();
  const canAct = useCan("operator");
  const { data, reload } = useData<{ checked_at: string | null; gaps: { source: string; subject: string; text: string }[]; looking: boolean }>("/api/catalog/published", []);
  const [error, setError] = useState("");
  async function look() {
    setError("");
    try { await api.post("/api/catalog/published/look"); reload(); } catch (e) { setError((e as Error).message); }
  }
  return (
    <>
      <Head title={t("Sources")} sub={t("Where OpsTend looks for new services and versions. Nothing is installed from them without your approval.")} />
      <Card title={t("Look")} sub={data?.checked_at ? t("Looked {time}", { time: when(data.checked_at, lang) }) : t("Not looked yet.")}
        action={canAct ? <button className="btn small" disabled={data?.looking} onClick={() => void look()}>{data?.looking ? t("Looking …") : t("Look now")}</button> : undefined}>
        {error && <p className="banner warn">{error}</p>}
        {data && data.gaps.length > 0 && (
          <details className="small" open>
            <summary>{t("What could not be checked ({count})", { count: data.gaps.length })}</summary>
            <ul>{data.gaps.map((gap, i) => <li key={i}>{gap.source}{gap.subject ? ` · ${gap.subject}` : ""}: {gap.text}</li>)}</ul>
          </details>
        )}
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

