// What the independent scans found: first on which machine or application, then per place
// in the order of urgency, with what was fixed lately.
import { useState } from "react";
import { api, type Finding, type Insight, type Job } from "../api";
import { Note } from "../components/Note";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { BigFact, Button, Groups, Link, List, Section, State, Text, type ActionResult } from "../elements";
import { useCan, useData, useLang, useT, useTn, when } from "../lib";
import { HostBox } from "../look/drawings";
import { type ScanSource, useSourceLine, useUnavailable } from "./VulnerabilityData";
import "./care.css";

const SEVERITIES = ["critical", "high", "medium", "low"] as const;
const TONES = { critical: "bad", high: "bad", medium: "warn", low: "info" } as const;
/** Up to this many findings every group is open: that is a page of a few screens. */
const ALL_OPEN = 20;
const urgent = (x: Finding) => x.severity === "critical" || x.severity === "high";
type Names = Record<string, string>;

/** What a place is called. A target the server does not name no longer exists. */
function useNameOf(names: Names | undefined) {
  const t = useT();
  return (target: string) => names?.[target] ?? t("No longer exists");
}

function useSeverity() {
  const t = useT();
  return { critical: t("Critical"), high: t("High"), medium: t("Medium"), low: t("Low") };
}

export function Security() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const canScan = useCan("operator");
  const severity = useSeverity();
  const line = useSourceLine();
  const unavailable = useUnavailable();
  const { data, reload, error } = useData<{ findings: Finding[]; network: Insight[]; resolved: Finding[]; source: ScanSource; names?: Names }>("/api/security");
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const flow = useJobFlow();
  const nameOf = useNameOf(data?.names);
  if (error && !data) return <Note id="security/load-error" alert>{error}</Note>;
  if (!data) return <Loading />;
  const f = data.findings;
  const source = data.source;
  const scanning = source.running || asking;
  async function scan(): Promise<ActionResult> {
    setNote("");
    setAsking(true);
    try {
      await api.post("/api/security/scan", {});
      reload();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setNote(reason);
      return { ok: false, reason };
    } finally {
      setAsking(false);
    }
  }
  const release = [
    ...(source.release?.versions ?? []).map((v) => ({ key: `version-${v.version}`, name: `OpsTend ${v.version}`, version: v, service: null })),
    ...(source.release?.services ?? []).map((s) => ({ key: `service-${s.workload}`, name: s.name, version: null, service: s })),
  ];
  const counts: [string, number, string?][] = [
    [t("Critical or high"), f.filter(urgent).length],
    [t("Known exploited"), f.filter((x) => x.kev).length, "CISA KEV"],
    [t("Reachable from outside"), f.filter((x) => x.exposed).length],
    [t("Hardening"), f.filter((x) => x.kind === "hardening").length, t("open items")],
  ];
  return (
    <>
      <div className="page-head care-head">
        <div>
          <h1>{t("Security")}</h1>
          <Text id="security/about" name={t("Security")} quiet>{t("Independent scans of packages, images and hardening. Known exploitation (KEV), exploit probability (EPSS) and exposure set the order.")}</Text>
        </div>
        {canScan && (
          <div className="row">
            <Button id="security/scan" name={t("Scan now")} effect="change" call="POST /api/security/scan" busy={scanning} onPress={scan}>{scanning ? t("Scanning …") : t("Scan now")}</Button>
          </div>
        )}
      </div>
      <div className="stack" data-testid="scan-source">
        <p className="small"><b>{t("Vulnerability data")}:</b> {line(source)} <Link id="security/source" name={t("Change the source")} to="/apps/system" /></p>
        {source.incomplete > 0 && <p className="small muted">{tn("{count} host or application could not be checked completely; it is listed below as incomplete.", "{count} hosts or applications could not be checked completely; they are listed below as incomplete.", source.incomplete)}</p>}
        {source.unreachable_since
          ? <div data-testid="vulnerability-unavailable"><Note id="security/unavailable">{unavailable(source.unreachable_since, source.problem)}</Note></div>
          : source.problem && <Note id="security/problem">{source.problem}</Note>}
        {note && <Note id="security/scan-error" alert>{note}</Note>}
      </div>
      <div className="grid cols-4">
        {counts.map(([name, value, hint], i) => <BigFact key={name} id={`security/count/${["high", "exploited", "exposed", "hardening"][i]}`} name={name} value={String(value)} hint={hint} />)}
      </div>
      <Places findings={f} nameOf={nameOf} />
      {release.length > 0 && (
        <Section id="security/coverage" name={t("Coverage of the running OpsTend release and security services")}>
          <p className="muted small">{t("Each node says itself which packages it has installed. This finds differences and mistakes; a node that was taken over can say anything.")}</p>
          <div data-testid="release-coverage">
            <List id="security/coverage/list" name={t("Coverage of the running OpsTend release and security services")} items={release} idOf={(r) => r.key} nameOf={(r) => r.name}>
              {({ version: v, service: s }) => v ? (
                <div className="stack small wide-line">
                  <div className="row between">
                    <b>{t("OpsTend")} {v.version}</b>
                    <State tone={v.evidence === "verified" && !v.not_compared?.length ? "ok" : "warn"}>
                      {v.evidence === "verified" ? t("evidence verified") : v.evidence === "mismatched" ? t("evidence does not match") : t("no evidence")}
                    </State>
                  </div>
                  <span className="muted">{t("Nodes")}: {v.nodes.join(", ")}{v.components > 0 && ` · ${tn("{count} component checked", "{count} components checked", v.components)}`}</span>
                  {v.reason && <span>{v.reason}</span>}
                  {v.mismatched.length > 0 && <span>{v.mismatched.join("; ")}</span>}
                  {v.evidence !== "missing" && !!v.not_compared?.length && <span>{t("Installed packages not compared on: {nodes}", { nodes: v.not_compared.join(", ") })}</span>}
                </div>
              ) : s && (
                <div className="stack small wide-line">
                  <div className="row between"><b>{s.name}</b><State tone={s.scanned ? "ok" : "warn"}>{s.scanned ? t("image scanned") : t("image not scanned")}</State></div>
                  <span className="muted">{s.node} · {s.images.map((i) => i.image.split("@")[1]?.slice(0, 19) ?? i.image).join(", ")}</span>
                </div>
              )}
            </List>
          </div>
        </Section>
      )}
      <Section id="security/findings" name={t("Findings by urgency")}>
        <Groups id="security/findings/list" name={t("Findings by urgency")} items={f} idOf={(x) => encodeURIComponent(x.id)} nameOf={(x) => x.title}
          groupOf={(x) => x.target} groupName={(target) => `${t("Findings by urgency")}: ${nameOf(target)}`}
          openAtFirst={(within) => f.length <= ALL_OPEN || within.some(urgent)} bounded={f.length > ALL_OPEN}
          heading={(target, within) => <PlaceHeading target={target} name={nameOf(target)} findings={within} />}
          stateOf={(x) => (x.severity === "low" ? undefined : x.severity === "medium" ? "warning" : "problem")}
          empty={source.unreachable_since ? t("No open findings are known, but without vulnerability data new flaws are not found.") : t("No open findings.")}>
          {(x) => (
            <div className={`stack small wide-line sev-stripe security-finding ${x.severity}`}>
              <div className="row between">
                <b>{x.title}</b>
                <div className="row">
                  {x.kev && <State tone="bad">KEV</State>}
                  {x.exposed && <State tone="warn">{t("public")}</State>}
                  {x.epss != null && <State tone="plain">{`EPSS ${(x.epss * 100).toFixed(0)} %`}</State>}
                  <State tone={TONES[x.severity]}>{severity[x.severity]}</State>
                </div>
              </div>
              {x.detail && <span className="muted">{x.detail}</span>}
              <span><span title={x.target}>{nameOf(x.target)}</span>{x.installed ? ` · ${x.installed}` : ""}{x.fixed ? ` → ${x.fixed}` : ""}</span>
              {x.recommendation && <span><b>{t("Recommendation")}:</b> {x.recommendation}</span>}
              {x.action && canScan && <div><Button id={`security/findings/list/${encodeURIComponent(x.id)}/prepare`} name={t("Prepare the change")} small effect="change" onPress={() => flow.start(() => api.post<Job>(`/api/security/findings/${encodeURIComponent(x.id)}/fix`))} /></div>}
              {x.other_action && canScan && <div><Button id={`security/findings/list/${encodeURIComponent(x.id)}/remove`} name={t("Prepare removal instead")} small effect="change" onPress={() => flow.start(() => api.post<Job>(`/api/security/findings/${encodeURIComponent(x.id)}/fix?other=true`))} /></div>}
            </div>
          )}
        </Groups>
      </Section>
      {data.resolved.length > 0 && (
        <Section id="security/fixed" name={t("Fixed in the last 30 days")} sub={t("Findings a later scan no longer found.")}>
          <List id="security/fixed/list" name={t("Fixed in the last 30 days")} items={data.resolved} idOf={(x) => encodeURIComponent(x.id)} nameOf={(x) => x.title}>
            {(x) => (
              <div className="stack small wide-line">
                <div className="row between"><b>{x.title}</b><State tone="ok">{t("fixed")}</State></div>
                <span><span title={x.target}>{nameOf(x.target)}</span> <span className="muted mono security-id">{x.target}</span>{x.installed ? ` · ${x.installed}` : ""}{x.fixed ? ` → ${x.fixed}` : ""}</span>
                <span className="muted">{t("Found {found}, fixed {fixed}", { found: when(x.first_seen, lang), fixed: when(x.resolved_at, lang) })}</span>
              </div>
            )}
          </List>
        </Section>
      )}
      {data.network.length > 0 && (
        <Section id="security/network" name={t("Network segmentation")}>
          <List id="security/network/list" name={t("Network segmentation")} items={data.network} idOf={(i) => encodeURIComponent(i.id)} nameOf={(i) => i.title}>
            {(i) => (
              <div className={`stack small wide-line sev-stripe security-finding ${i.severity}`}>
                <b>{i.title}</b><span className="muted">{i.detail}</span>
                <div>
                  <Link id={`security/network/list/${encodeURIComponent(i.id)}/firewall`} name={t("View firewall")} to="/network/vlans" look="plain" small />
                </div>
              </div>
            )}
          </List>
        </Section>
      )}
      {flow.dialog}
    </>
  );
}

/** Each machine or application with findings, as a box that holds how many of which urgency. */
function Places({ findings, nameOf }: { findings: Finding[]; nameOf: (target: string) => string }) {
  const t = useT();
  const tn = useTn();
  const words = useSeverity();
  if (findings.length === 0) return null;
  const by = new Map<string, Finding[]>();
  findings.forEach((x) => by.set(x.target, [...(by.get(x.target) ?? []), x]));
  const open = (n: number) => tn("{count} finding", "{count} findings", n);
  return (
    <Section id="security/places" name={t("Where they are")}>
      <div className="security-places">
        {[...by].map(([target, list]) => (
          <div key={target} title={target}>
            <HostBox label={`${nameOf(target)}: ${open(list.length)}`} host={{ key: target, name: nameOf(target), note: open(list.length) }}
              inside={SEVERITIES.filter((s) => list.some((x) => x.severity === s)).map((s) => ({
                key: s, name: String(list.filter((x) => x.severity === s).length), state: { tone: TONES[s], word: words[s] },
              }))} />
          </div>
        ))}
      </div>
    </Section>
  );
}

/** The head of a group: where, and how many of which urgency. */
function PlaceHeading({ target, name, findings }: { target: string; name: string; findings: Finding[] }) {
  const tn = useTn();
  const words = useSeverity();
  return (
    <span className="row security-group">
      <b>{name}</b>
      <span className="muted small mono security-id">{target}</span>
      <span className="small">{tn("{count} finding", "{count} findings", findings.length)}</span>
      {SEVERITIES.filter((s) => findings.some((x) => x.severity === s)).map((s) => (
        <State key={s} tone={TONES[s]}>{`${findings.filter((x) => x.severity === s).length} ${words[s]}`}</State>
      ))}
    </span>
  );
}
