import { useState } from "react";
import { api, type Finding, type Insight, type Job } from "../api";
import { Card, Empty, Kpi, Loading, Pill, useJobFlow } from "../components/ui";
import { href, useCan, useData, useLang, useT, when, useTn } from "../lib";
import { type ScanSource, useSourceLine, useUnavailable } from "./VulnerabilityData";

export function Security() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const canScan = useCan("operator");
  const line = useSourceLine();
  const unavailable = useUnavailable();
  const { data, reload } = useData<{ findings: Finding[]; network: Insight[]; resolved: Finding[]; source: ScanSource }>("/api/security");
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const flow = useJobFlow();
  if (!data) return <Loading />;
  const f = data.findings;
  const by = (k: Finding["kind"]) => f.filter((x) => x.kind === k);
  const source = data.source;
  const scanning = source.running || asking;
  async function scan() {
    setNote("");
    setAsking(true);
    try {
      await api.post("/api/security/scan", {});
      reload();
    } catch (e) {
      setNote(String((e as Error).message));
    } finally {
      setAsking(false);
    }
  }
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{t("Security")}</h1>
          <p className="muted">{t("Independent scans of packages, images and hardening. Known exploitation (KEV), exploit probability (EPSS) and exposure set the order.")}</p>
        </div>
        {canScan && (
          <div className="row">
            <button className="btn" disabled={scanning} onClick={scan}>{scanning ? t("Scanning …") : t("Scan now")}</button>
          </div>
        )}
      </div>
      <div className="stack" data-testid="scan-source">
        <p className="small"><b>{t("Vulnerability data")}:</b> {line(source)} <a href={href("/apps/system")}>{t("Change the source")}</a></p>
        {source.incomplete > 0 && <p className="small muted">{tn("{count} host or application could not be checked completely; it is listed below as incomplete.", "{count} hosts or applications could not be checked completely; they are listed below as incomplete.", source.incomplete)}</p>}
        {source.unreachable_since
          ? <div className="banner warn small" data-testid="vulnerability-unavailable">{unavailable(source.unreachable_since, source.problem)}</div>
          : source.problem && <div className="banner warn small">{source.problem}</div>}
        {note && <div className="banner warn small">{note}</div>}
      </div>
      <div className="grid cols-4">
        <Kpi label={t("Critical or high")} value={f.filter((x) => ["critical", "high"].includes(x.severity)).length} />
        <Kpi label={t("Known exploited")} value={f.filter((x) => x.kev).length} hint="CISA KEV" />
        <Kpi label={t("Reachable from outside")} value={f.filter((x) => x.exposed).length} />
        <Kpi label={t("Hardening")} value={by("hardening").length} hint={t("open items")} />
      </div>
      {(source.release?.versions?.length || source.release?.services?.length) ? (
        <Card title={t("Coverage of the running OpsTend release and security services")} flush>
          <div data-testid="release-coverage">
            {(source.release?.versions ?? []).map((v) => (
              <div key={v.version} className="item">
                <div className="row between">
                  <span className="title">{t("OpsTend")} {v.version}</span>
                  <Pill state={v.evidence === "verified" ? "ok" : "warning"}>
                    {v.evidence === "verified" ? t("evidence verified") : v.evidence === "mismatched" ? t("evidence does not match") : t("no evidence")}
                  </Pill>
                </div>
                <p className="small muted">{t("Nodes")}: {v.nodes.join(", ")}{v.components > 0 && ` · ${tn("{count} component checked", "{count} components checked", v.components)}`}</p>
                {v.reason && <p className="small">{v.reason}</p>}
                {v.mismatched.length > 0 && <p className="small">{v.mismatched.join("; ")}</p>}
              </div>
            ))}
            {(source.release?.services ?? []).map((s) => (
              <div key={s.workload} className="item">
                <div className="row between">
                  <span className="title">{s.name}</span>
                  <Pill state={s.scanned ? "ok" : "warning"}>{s.scanned ? t("image scanned") : t("image not scanned")}</Pill>
                </div>
                <p className="small muted">{s.node} · {s.images.map((i) => i.image.split("@")[1]?.slice(0, 19) ?? i.image).join(", ")}</p>
              </div>
            ))}
          </div>
        </Card>
      ) : null}
      <Card title={t("Findings by urgency")} flush>
        {f.length === 0 && <Empty>{source.unreachable_since ? t("No open findings are known, but without vulnerability data new flaws are not found.") : t("No open findings.")}</Empty>}
        {f.map((x) => (
          <div key={x.id} className={`item sev-stripe ${x.severity}`} data-zorec={`finding-${x.id}`}>
            <div className="row between">
              <span className="title">{x.title}</span>
              <div className="row">
                {x.kev && <span className="pill bad plain">KEV</span>}
                {x.exposed && <span className="pill warn plain">{t("public")}</span>}
                {x.epss != null && <span className="pill plain">EPSS {(x.epss * 100).toFixed(0)} %</span>}
                <Pill state={x.severity} />
              </div>
            </div>
            {x.detail && <span className="muted small">{x.detail}</span>}
            <span className="small">{x.target}{x.installed ? ` · ${x.installed}` : ""}{x.fixed ? ` → ${x.fixed}` : ""}</span>
            {x.recommendation && <span className="small"><b>{t("Recommendation")}:</b> {x.recommendation}</span>}
            {x.action && canScan && <div><button className="btn small" onClick={() => flow.start(() => api.post<Job>(`/api/security/findings/${encodeURIComponent(x.id)}/fix`))}>{t("Prepare the change")}</button></div>}
          </div>
        ))}
      </Card>
      {data.resolved.length > 0 && (
        <Card title={t("Fixed in the last 30 days")} sub={t("Findings a later scan no longer found.")} flush>
          {data.resolved.map((x) => (
            <div key={x.id} className="item" data-zorec={`fixed-${x.id}`}>
              <div className="row between">
                <span className="title">{x.title}</span>
                <span className="pill ok plain">{t("fixed")}</span>
              </div>
              <span className="small">{x.target}{x.installed ? ` · ${x.installed}` : ""}{x.fixed ? ` → ${x.fixed}` : ""}</span>
              <span className="small muted">{t("Found {found}, fixed {fixed}", { found: when(x.first_seen, lang), fixed: when(x.resolved_at, lang) })}</span>
            </div>
          ))}
        </Card>
      )}
      {data.network.length > 0 && (
        <Card title={t("Network segmentation")} flush>
          {data.network.map((i) => <div key={i.id} className={`item sev-stripe ${i.severity}`}><span className="title">{i.title}</span><span className="muted small">{i.detail}</span><a className="small" href={href("/network/vlans")}>{t("View firewall")}</a></div>)}
        </Card>
      )}
      {flow.dialog}
    </>
  );
}
