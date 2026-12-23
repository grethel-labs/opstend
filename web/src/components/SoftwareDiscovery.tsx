import { useState } from "react";
import { api } from "../api";
import { Button, Choice, Field, Link, List, Section, Switch, type ActionResult } from "../elements";
import { useCan, useT } from "../lib";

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

  async function search(): Promise<ActionResult> {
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
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(false);
    }
  }

  const found = report ? [...report.catalog, ...report.repositories, ...(report.vendor_alternatives ?? [])] : [];
  const origin = (item: Candidate) => (item.source === "catalog" ? t("Catalog") : item.source === "vendor" ? t("Proprietary") : "GitHub");
  const short = (item: Candidate) => item.reference.replace(/^https:\/\//, "").replace(/[^a-zA-Z0-9.-]+/g, "-");
  return (
    <Section id="compare" name={t("Compare software")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void search(); }}>
        <div className="app-fields">
          <Field id="compare/query" name={t("Search the catalog")} field="catalog-query" maxLength={120} value={query} onChange={setQuery} />
          <Choice id="compare/category" name={t("Category")} field="software-purpose" value={purpose} onChange={setPurpose} effect="look"
            options={[{ value: "", name: t("Any") }, ...purposes.map((value) => ({ value, name: t(value) }))]} />
        </div>
        <Switch id="compare/public" name={t("Include public GitHub projects")} on={publicSources} effect="look" disabled={!purpose && t("Choose a category first.")} onChange={setPublicSources} />
        <Switch id="compare/proprietary" name={t("Include proprietary alternatives")} on={vendors} effect="look" onChange={setVendors} />
        <div><Button id="compare/search" name={t("Search")} look="primary" effect="look" submit busy={busy} onPress={search} /></div>
      </form>
      {error && <p className="banner warn">{error}</p>}
      {report?.public_complete === false && <p className="banner warn">{t("The public search was incomplete.")}</p>}
      {report && <p className="muted small">{t("This search does not scan installation artifacts.")}</p>}
      {report && (
        <List id="compare/results" name={t("Search")} items={found} idOf={short} nameOf={(item) => item.name} empty={t("No software found.")}>
          {(item) => (
            <div className="item stack">
              <div className="row between">
                <b>{item.name}</b>
                <span className="small muted">{origin(item)}</span>
              </div>
              {item.description && <span>{item.description}</span>}
              <div className="row wrap small">
                {item.version && <span>v{item.version}</span>}
                {item.last_push && <span>{t("Last push {date}", { date: item.last_push.slice(0, 10) })}</span>}
                {item.source === "github" && <span>{item.license || t("Unknown license")}</span>}
                {item.source === "vendor" && <>
                  <Link id={`compare/results/${short(item)}/vendor`} name={t("Vendor information")} href={item.reference} />
                  {item.license_source && <Link id={`compare/results/${short(item)}/terms`} name={t("License terms")} href={item.license_source} />}
                </>}
                {item.open_source && <span>{t("Open-source license reported")}</span>}
                {item.source === "github" && <Link id={`compare/results/${short(item)}/source`} name={t("Source")} href={item.reference} />}
                {canAct && item.source !== "vendor" && (item.adapter
                  ? <Link id={`compare/results/${short(item)}/open`} name={t("Open in catalog")} to={`/apps/install/${encodeURIComponent(item.adapter)}`} />
                  : <Link id={`compare/results/${short(item)}/analyze`} name={t("Analyze repository")} to={`/apps/new?repo=${encodeURIComponent(item.reference)}`} />)}
              </div>
            </div>
          )}
        </List>
      )}
    </Section>
  );
}
