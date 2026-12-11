import { useState } from "react";
import { api } from "../api";
import { href, useCan, useT } from "../lib";
import { Card, Empty } from "./ui";

type Candidate = {
  name: string;
  description: string;
  source: "catalog" | "github" | "vendor";
  license_source?: string;
  reference: string;
  adapter?: string;
  status?: string;
  version?: string;
  license?: string;
  open_source?: boolean;
  last_push?: string;
  archived?: boolean;
};
type Report = { catalog: Candidate[]; repositories: Candidate[]; vendor_alternatives?: Candidate[]; public_complete: boolean | null };
const purposes = ["office", "development", "iot", "media", "monitoring", "security"] as const;

export function SoftwareDiscovery() {
  const t = useT();
  const canAct = useCan("operator");
  const [query, setQuery] = useState("");
  const [purpose, setPurpose] = useState("");
  const [publicSources, setPublicSources] = useState(false);
  const [vendors, setVendors] = useState(false);
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function search() {
    setBusy(true);
    setError("");
    setReport(null);
    const params = new URLSearchParams({ query, vendor: String(vendors) });
    if (purpose) {
      params.set("purpose", purpose);
      params.set("public", String(publicSources));
    }
    try {
      setReport(await api.get<Report>(`/api/catalog/discovery?${params}`));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title={t("Compare software")}>
      <form className="row wrap" onSubmit={(e) => { e.preventDefault(); void search(); }}>
        <label className="lbl">{t("Search the catalog")}
          <input className="field" name="catalog-query" maxLength={120} value={query} onChange={(e) => setQuery(e.target.value)} />
        </label>
        <label className="lbl">{t("Category")}
          <select className="field" name="software-purpose" value={purpose} onChange={(e) => setPurpose(e.target.value)}>
            <option value="">{t("Any")}</option>
            {purposes.map((value) => <option key={value} value={value}>{t(value)}</option>)}
          </select>
        </label>
        <label className="row"><input type="checkbox" checked={publicSources} disabled={!purpose} onChange={(e) => setPublicSources(e.target.checked)} />{t("Include public GitHub projects")}</label>
        <label className="row"><input type="checkbox" checked={vendors} onChange={(e) => setVendors(e.target.checked)} />{t("Include proprietary alternatives")}</label>
        <button className="btn primary" disabled={busy}>{t("Search")}</button>
      </form>
      {error && <p className="banner warn">{error}</p>}
      {report?.public_complete === false && <p className="banner warn">{t("The public search was incomplete.")}</p>}
      {report && <p className="muted small">{t("This search does not scan installation artifacts.")}</p>}
      {report && report.catalog.length === 0 && report.repositories.length === 0 && !report.vendor_alternatives?.length && <Empty>{t("No software found.")}</Empty>}
      {report && [...report.catalog, ...report.repositories, ...(report.vendor_alternatives ?? [])].map((item) => (
        <div className="item stack" key={item.reference}>
          <div className="row between">
            <b>{item.name}</b>
            <span className="small muted">{item.source === "catalog" ? t("Catalog") : item.source === "vendor" ? t("Proprietary") : "GitHub"}</span>
          </div>
          {item.description && <span>{item.description}</span>}
          <div className="row wrap small">
            {item.version && <span>v{item.version}</span>}
            {item.last_push && <span>{t("Last push {date}", { date: item.last_push.slice(0, 10) })}</span>}
            {item.source === "github" && <span>{item.license || t("Unknown license")}</span>}
            {item.source === "vendor" && <>
              <a href={item.reference} target="_blank" rel="noreferrer">{t("Vendor information")}</a>
              {item.license_source && <a href={item.license_source} target="_blank" rel="noreferrer">{t("License terms")}</a>}
            </>}
            {item.open_source && <span>{t("Open-source license reported")}</span>}
            {item.source === "github" && <a href={item.reference} target="_blank" rel="noreferrer">{t("Source")}</a>}
            {canAct && item.source !== "vendor" && (item.adapter
              ? <a href={href(`/apps/install/${encodeURIComponent(item.adapter)}`)}>{t("Open in catalog")}</a>
              : <a href={href(`/apps/new?repo=${encodeURIComponent(item.reference)}`)}>{t("Analyze repository")}</a>)}
          </div>
        </div>
      ))}
    </Card>
  );
}
