import { useState } from "react";
import { api, type Job } from "../api";
import { AppVersions } from "../components/AppVersions";
import { Card, Empty, Loading, Pill, useJobFlow } from "../components/ui";
import { RolePill } from "../components/ServiceRole";
import { go, href, useCan, useData, useT } from "../lib";
import { useCategoryName } from "./categories";
import { FoundFacts } from "./FoundFacts";
import { useSlotSetups } from "./slots";
import { useSignatureText } from "./ProgramTile";
import { installPath, shopPath } from "./routes";
import { useInstanceState } from "./instanceState";
import { UpdateBand } from "./UpdateBand";
import type { ProgramDetail } from "./types";

const PILL: Record<string, string> = { curated: "ok", approved: "ok", tested: "info", draft: "warn" };

/** One program: what it is, its variants, where it runs, its update, what it may reach. */
export function ProgramPage({ id }: { id: string }) {
  const t = useT();
  const instanceState = useInstanceState();
  const categoryName = useCategoryName();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const flow = useJobFlow();
  const { data, error, reload } = useData<ProgramDetail>(`/api/apps/programs/${encodeURIComponent(id)}`, ["job", "workload", "adapter_build"]);
  const signatureText = useSignatureText();
  const slotSetups = useSlotSetups();
  const [problem, setProblem] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  if (!data) return error ? <Card><Empty>{/404|unknown/i.test(error) ? t("This program does not exist.") : error}</Empty></Card> : <Loading />;

  const status = (s: string) => ({ curated: t("Built in"), approved: t("Approved"), tested: t("Tested"), draft: t("Draft: sandbox only") })[s] ?? s;
  const origin = { builtin: t("Built in"), source: t("From a source"), own: t("Your own") }[data.origin];
  const fallback = data.variants.find((v) => !v.part) ?? data.variants[0];
  const shown = data.variants.find((v) => v.adapter === (chosen ?? data.instances[0]?.variant ?? fallback?.adapter)) ?? fallback;
  const def = shown?.definition;
  const attempt = async (call: () => Promise<unknown>) => {
    setProblem(null);
    try { await call(); reload(); } catch (e) { setProblem(String((e as Error).message)); }
  };
  const waiting = data.waiting;

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href(shopPath())}>{t("Applications")}</a></div>
          <h1>{data.name}</h1>
          <p className="muted">{data.description}</p>
          <div className="row small">
            {data.system && <RolePill role="system" />}
            <span className={`pill plain ${PILL[data.status] ?? ""}`}>{status(data.status)}</span>
            <span className="muted">{[categoryName(data.category), data.publisher, origin, `v${data.version}`].filter(Boolean).join(" · ")}</span>
            {data.repository && <a href={data.repository} target="_blank" rel="noreferrer">{data.repository.replace("https://github.com/", "")}</a>}
          </div>
        </div>
        <div className="row">
        {slotSetups(data).filter((x) => !x.admin || isAdmin).map((x) => <a key={x.slot} className="btn" href={href(x.path)}>{x.label}</a>)}
        {canAct && fallback && !data.found && !slotSetups(data).some((x) => x.replacesInstall) && <a className="btn primary" href={href(installPath(data.id))}>{data.instances.length ? t("Install another") : t("Install")}</a>}
        </div>
      </div>
      {data.problems.map((p) => <div key={p.text} className="banner warn small">{p.text}</div>)}
      {problem && <div className="banner warn small">{problem}</div>}
      {flow.dialog}

      {waiting && (
        <div className="banner" data-testid="waiting-version">
          <b>{t("Version {version} waits", { version: waiting.version })}</b>
          {waiting.reasons.map((r) => <div key={r.text} className="small">{r.text}</div>)}
          {(waiting.items ?? []).map((w) => (
            <div key={w.adapter} className="stack"><div className="row between small" data-testid="waiting-item">
              <span>{waiting.items!.length > 1 && <b>{data.variants.find((v) => v.adapter === w.adapter)?.label ?? w.adapter} · </b>}{t("Version {version} waits", { version: w.version })}</span>
              <span className="row">
                {canAct && (w.key
                  ? <button className="btn small" onClick={() => void attempt(async () => {
                    const r = await api.post<{ saved: string }>("/api/catalog/published/take", { key: w.key });
                    go(`${installPath(r.saved)}${installPath(r.saved).includes("?") ? "&" : "?"}pending=1`);
                  })}>{t("Try version {version} in a sandbox", { version: w.version })}</button>
                  : <a className="btn small" href={href(`${installPath(w.adapter)}?pending=1`)}>{t("Try version {version} in a sandbox", { version: w.version })}</a>)}
                {isAdmin && <button className="btn small" onClick={() => void attempt(() => w.key
                  ? api.post("/api/catalog/published/approve", { key: w.key })
                  : api.post(`/api/catalog/${encodeURIComponent(w.adapter)}/approve`, {}))}>{t("Approve version {version}", { version: w.version })}</button>}
              </span>
            </div>
            {w.key && <FoundFacts id={w.key} />}
            </div>
          ))}
        </div>
      )}

      {data.found && (
        <Card title={t("Found in your sources")} sub={`${data.found.release}${data.publisher ? ` · ${data.publisher}` : ""}`}>
          <div className="stack small" data-testid="found-card">
            <div className="row"><span className={`pill plain ${data.found.signature === "verified" ? "ok" : data.found.signature === "failed" ? "bad" : "warn"}`}>{signatureText(data.found.signature)}</span>
              <a href={data.found.file_url} target="_blank" rel="noreferrer">{t("Read the adapter")}</a></div>
            <FoundFacts id={data.found.key} />
            {data.found.problems.length > 0 && <ul className="checklist">{data.found.problems.map((x) => <li key={x.text}><span className="attn">!</span><span>{x.text}</span></li>)}</ul>}
            {canAct && data.found.problems.length === 0 && <div><button className="btn primary small" onClick={() => void attempt(async () => {
              const r = await api.post<{ saved: string }>("/api/catalog/published/take", { key: data.found!.key });
              go(installPath(r.saved));
            })}>{t("Try it in a sandbox")}</button></div>}
          </div>
        </Card>
      )}

      {data.instances.length > 0 && (
        <Card title={t("Where it runs")}>
          <div className="stack">
            {data.instances.map((i) => (
              <div key={i.workload} className="item stack" data-testid="instance-row">
                <div className="row between">
                  <span><a href={href(`/apps/${encodeURIComponent(i.workload)}`)}><b>{i.name}</b></a> <span className="muted small">v{i.version}{i.host_name ? ` · ${i.host_name}` : ""}{i.environment === "sandbox" ? ` · ${t("Sandbox")}` : ""}</span></span>
                  {(() => { const st = instanceState(i); return st.notRunning
                    ? <span className="row"><Pill state="scheduled">{st.label}</Pill><a className="btn small" href={st.jobHref}>{st.jobLabel}</a>{canAct && st.discardable && <button className="btn small" onClick={() => void attempt(() => api.post(`/api/workloads/${encodeURIComponent(i.workload)}/discard`))}>{t("Discard")}</button>}</span>
                    : <Pill state={i.state === "running" ? "ok" : i.state}>{t(i.state)}</Pill>; })()}
                </div>
                {i.update && <UpdateBand instance={i} update={i.update} program={data.id} full />}
              </div>
            ))}
          </div>
        </Card>
      )}

      <Card title={t("Variants")} sub={data.variants.length > 1 ? t("You choose the variant while installing; each says what it needs.") : undefined} flush>
        {data.variants.length === 0 ? <Empty>{t("Nothing is taken over from this source yet.")}</Empty> : (
          <div className="table-wrap" tabIndex={0}><table>
            <thead><tr><th>{t("Variant")}</th><th>{t("Version")}</th><th>{t("Needs")}</th><th /></tr></thead>
            <tbody>{data.variants.map((v) => (
              <tr key={v.adapter} data-testid="variant-row" aria-selected={v.adapter === shown?.adapter} onClick={() => setChosen(v.adapter)}>
                <td><b>{v.label}</b>{v.part && <span className="pill plain"> {t("Only a part")}</span>}<span className="sub">{v.summary}</span></td>
                <td>{v.version} <span className={`pill plain ${PILL[v.status] ?? ""}`}>{status(v.status)}</span></td>
                <td className="small">{v.resources.cpus} CPU · {v.resources.memory_mb} MB · {v.resources.storage_gb} GB{v.devices.length ? ` · ${v.devices.join(", ").toUpperCase()}` : ""} · {v.egress === "none" ? t("No internet") : v.egress === "internet" ? t("Internet") : t("Selected hosts")}</td>
                <td>{canAct && <a className="btn small" href={href(installPath(data.id, v.adapter))}>{v.status === "draft" || v.status === "tested" ? t("Try it in a sandbox") : t("Install")}</a>}
                  {isAdmin && v.status === "tested" && <button className="btn small" onClick={(e) => { e.stopPropagation(); void attempt(() => api.post(`/api/catalog/${encodeURIComponent(v.adapter)}/approve`, {})); }}>{t("Approve the adapter")}</button>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>

      {def && (
        <Card title={t("What it may reach")} sub={shown?.label}>
          <div data-testid="may-reach" className="stack small">
            <div><b>{t("Network")}</b>: {def.network.egress === "none" ? t("No internet") : def.network.egress === "internet" ? t("The whole internet") : `${t("Only selected hosts")}: ${def.network.egress_hosts.join(", ")}`}</div>
            <div><b>{t("Ports")}</b>: {def.services.flatMap((s) => s.ports.map((p) => `${s.name} ${p.container}/${p.protocol} (${p.exposure === "internal" ? t("inside only") : p.exposure === "lan" ? t("local network") : t("public")})`)).join(", ") || "–"}</div>
            <div><b>{t("Devices")}</b>: {def.devices.map((d) => d.kind).join(", ") || "–"}</div>
            <div><b>{t("Resources")}</b>: {def.resources.cpus} CPU · {def.resources.memory_mb} MB · {def.resources.storage_gb} GB</div>
          </div>
        </Card>
      )}

      {data.instances.filter((i) => i.environment === "production").map((i, _, all) => (
        <div key={i.workload} className="stack">
        {all.length > 1 && <h3>{i.name}</h3>}
        <AppVersions workload={i.workload} canAct={canAct} onAction={(action, extra) => flow.start(() => api.post<Job>(`/api/workloads/${i.workload}/actions`, { action, ...extra }))} />
        </div>
      ))}
    </>
  );
}
