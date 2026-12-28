import { useState } from "react";
import { api, type Job } from "../api";
import { AppVersions } from "../components/AppVersions";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { RolePill } from "../components/ServiceRole";
import { Button, Fact, Facts, Link, List, Section, State, type ActionResult, type Tone } from "../elements";
import { go, useCan, useData, useT } from "../lib";
import { Flow, type Thing } from "../look/drawings";
import { useCategoryName } from "./categories";
import { discardDraft } from "./discard";
import { useConfirm } from "./Confirm";
import { FoundFacts } from "./FoundFacts";
import { useSlotSetups } from "./slots";
import { useSignatureText } from "./ProgramTile";
import { installPath, shopPath } from "./routes";
import { instanceTone, useInstanceState } from "./instanceState";
import { UpdateBand } from "./UpdateBand";
import type { Instance, ProgramDetail } from "./types";
import "./shop.css";

const TONE: Record<string, Tone> = { curated: "ok", approved: "ok", tested: "info", draft: "warn" };

/** One program: what waits for a person, where it runs and what it may reach as drawings, its
 * variants and the versions of what runs. */
export function ProgramPage({ id }: { id: string }) {
  const t = useT();
  const instanceState = useInstanceState();
  const categoryName = useCategoryName();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const flow = useJobFlow();
  const confirm = useConfirm("program-confirm");
  const { data, error, reload } = useData<ProgramDetail>(`/api/apps/programs/${encodeURIComponent(id)}`, ["job", "workload", "adapter_build"]);
  const signatureText = useSignatureText();
  const slotSetups = useSlotSetups();
  const [problem, setProblem] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  if (!data) return error ? <Section id="missing" name={t("This program does not exist.")} title={null}><div className="empty">{/404|unknown/i.test(error) ? t("This program does not exist.") : error}</div></Section> : <Loading />;

  const status = (s: string) => ({ curated: t("Built in"), approved: t("Approved"), tested: t("Tested"), draft: t("Draft: sandbox only") })[s] ?? s;
  const origin = { builtin: t("Built in"), source: t("From a source"), own: t("Your own") }[data.origin];
  const fallback = data.variants.find((v) => !v.part) ?? data.variants[0];
  const shown = data.variants.find((v) => v.adapter === (chosen ?? data.instances[0]?.variant ?? fallback?.adapter)) ?? fallback;
  const def = shown?.definition;
  const attempt = async (call: () => Promise<unknown>): Promise<ActionResult> => {
    setProblem(null);
    try { await call(); reload(); return { ok: true }; } catch (e) {
      const reason = String((e as Error).message);
      setProblem(reason);
      return { ok: false, reason };
    }
  };
  const take = (key: string) => attempt(async () => {
    // `pending`: it waits beside an approved entry; else it became an entry of its own.
    const r = await api.post<{ saved: string; pending: string | null }>("/api/catalog/published/take", { key });
    const path = installPath(r.saved);
    go(r.pending ? `${path}${path.includes("?") ? "&" : "?"}pending=1` : path);
  });
  const discard = (i: Instance) => confirm.ask({
    title: t("Discard {name}?", { name: i.name }), say: t("What was planned is removed. Nothing runs that could be lost."), yes: t("Discard"), danger: true,
    run: () => discardDraft(i.workload, reload),
  });
  const waiting = data.waiting;
  const setups = slotSetups(data).filter((x) => !x.admin || isAdmin);
  const egress = (e: "none" | "allowlist" | "internet") => (e === "none" ? t("No internet") : e === "internet" ? t("Internet") : t("Selected hosts"));
  const runs: Thing[] = data.instances.map((i) => {
    const st = instanceState(i);
    return {
      key: i.workload, name: i.name, note: [i.host_name, `v${i.version}`].filter(Boolean).join(" · "),
      state: { tone: instanceTone(i), word: st.notRunning ? st.label! : t(i.state) },
      to: { id: `program/flow/${i.workload}`, path: `/apps/${encodeURIComponent(i.workload)}` },
    };
  });
  const ports = def?.services.flatMap((s) => s.ports.filter((p) => p.exposure !== "internal")) ?? [];
  const reach = def && [
    ...(ports.length ? [{ things: [{ key: "from", name: ports.some((p) => p.exposure === "public") ? t("Internet") : t("local network") }] }] : []),
    { by: ports.length ? ports.map((p) => `${p.container}/${p.protocol}`).join(", ") : undefined, things: [{ key: "app", name: data.name }] },
    ...(def.network.egress === "none" ? [] : [{
      by: egress(def.network.egress), things: [{ key: "to", name: def.network.egress === "internet" ? t("The whole internet") : def.network.egress_hosts.join(", ") || t("Selected hosts") }],
    }]),
  ];

  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="program/back" name={t("Applications")} to={shopPath()} look="text" /></div>
          <h1>{data.name}</h1>
          <p className="muted">{data.description}</p>
          <div className="row small">
            {data.system && <RolePill role="system" />}
            <State tone={TONE[data.status] ?? "plain"}>{status(data.status)}</State>
            <span className="muted">{[categoryName(data.category), data.publisher, origin, `v${data.version}`].filter(Boolean).join(" · ")}</span>
            {data.repository && <Link id="program/repository" name={data.repository.replace("https://github.com/", "")} href={data.repository} look="text" />}
          </div>
        </div>
        <div className="row">
          {setups.map((x) => <Link key={x.slot} id={`program/setup-${x.slot}`} name={x.label} to={x.path} look="plain" />)}
          {canAct && fallback && !data.found && !slotSetups(data).some((x) => x.replacesInstall) && <Link id="program/install" name={data.instances.length ? t("Install another") : t("Install")} to={installPath(data.id)} look="primary" />}
        </div>
      </div>
      {data.problems.map((p) => <div key={p.text} className="banner warn small">{p.text}</div>)}
      {problem && <div className="banner warn small">{problem}</div>}
      {flow.dialog}
      {confirm.dialog}

      {waiting && (
        <Section id="waiting" name={t("Version {version} waits", { version: waiting.version })} data-testid="waiting-version" data-waits="">
          {waiting.reasons.map((r) => <div key={r.text} className="small">{r.text}</div>)}
          {(waiting.items ?? []).map((w) => (
            <div key={w.adapter} className="stack"><div className="row between small" data-testid="waiting-item">
              <span>{waiting.items!.length > 1 && <b>{data.variants.find((v) => v.adapter === w.adapter)?.label ?? w.adapter} · </b>}{t("Version {version} waits", { version: w.version })}</span>
              <span className="row">
                {canAct && (w.key
                  ? <Button id={`waiting/${w.adapter}/try`} name={t("Try version {version} in a sandbox", { version: w.version })} small effect="change" by="person" onPress={() => take(w.key!)} />
                  : <Link id={`waiting/${w.adapter}/try`} name={t("Try version {version} in a sandbox", { version: w.version })} small to={`${installPath(w.adapter)}?pending=1`} look="plain" />)}
                {isAdmin && <Button id={`waiting/${w.adapter}/approve`} name={t("Approve version {version}", { version: w.version })} small effect="change" by="person"
                  onPress={() => attempt(() => w.key
                    ? api.post("/api/catalog/published/approve", { key: w.key })
                    : api.post(`/api/catalog/${encodeURIComponent(w.adapter)}/approve`, {}))} />}
              </span>
            </div>
            {w.key && <FoundFacts id={w.key} />}
            </div>
          ))}
        </Section>
      )}

      {data.found && (
        <Section id="found" name={t("Found in your sources")} sub={`${data.found.release}${data.publisher ? ` · ${data.publisher}` : ""}`}>
          <div className="stack small" data-testid="found-card">
            <div className="row">
              <State tone={data.found.signature === "verified" ? "ok" : data.found.signature === "failed" ? "bad" : "warn"}>{signatureText(data.found.signature)}</State>
              <Link id="found/file" name={t("Read the adapter")} href={data.found.file_url} look="text" />
            </div>
            <FoundFacts id={data.found.key} />
            {data.found.problems.length > 0 && <ul className="checklist">{data.found.problems.map((x) => <li key={x.text}><span className="attn">!</span><span>{x.text}</span></li>)}</ul>}
            {canAct && data.found.problems.length === 0 && <div><Button id="found/take" name={t("Try it in a sandbox")} small look="primary" effect="change" by="person" onPress={() => take(data.found!.key)} /></div>}
          </div>
        </Section>
      )}

      {data.instances.length > 0 && (
        <Section id="runs" name={t("Where it runs")} flush>
          <div className="body">
            <Flow label={t("{name} runs at: {places}", { name: data.name, places: runs.map((r) => `${r.name} (${r.note})`).join(", ") })}
              stages={[{ things: [{ key: "origin", name: origin, note: `v${data.version}` }] }, { things: runs }]} />
          </div>
          <List id="runs/list" name={t("Where it runs")} items={data.instances} idOf={(i) => i.workload} nameOf={(i) => i.name}>
            {(i) => {
              const st = instanceState(i);
              return (
                <div className="instance" data-testid="instance-row">
                  <div className="row between">
                    <span><Link id={`runs/list/${i.workload}/open`} name={i.name} to={`/apps/${encodeURIComponent(i.workload)}`} look="text" /> <span className="muted small">v{i.version}{i.host_name ? ` · ${i.host_name}` : ""}{i.environment === "sandbox" ? ` · ${t("Sandbox")}` : ""}</span></span>
                    {st.notRunning
                      ? <span className="row"><State tone={instanceTone(i)}>{st.label}</State><Link id={`runs/list/${i.workload}/job`} name={st.jobLabel} to={st.jobHref.replace(/^#/, "")} small look="plain" />{canAct && st.discardable && <Button id={`runs/list/${i.workload}/discard`} name={t("Discard")} small effect="change" onPress={() => discard(i)} />}</span>
                      : <State tone={instanceTone(i)}>{t(i.state)}</State>}
                  </div>
                  {i.update && <UpdateBand id={`runs/list/${i.workload}/update`} instance={i} update={i.update} program={data.id} full />}
                </div>
              );
            }}
          </List>
        </Section>
      )}

      {def && reach && (
        <Section id="reach" name={t("What it may reach")} sub={shown?.label}>
          <div data-testid="may-reach" className="stack small">
            <Flow label={t("Network of {name}", { name: data.name })} stages={reach} />
            <div className="facts-reach">
              <Facts>
                <Fact id="reach/network" name={t("Network")} value={def.network.egress === "none" ? t("No internet") : def.network.egress === "internet" ? t("The whole internet") : `${t("Only selected hosts")}: ${def.network.egress_hosts.join(", ")}`} />
                <Fact id="reach/ports" name={t("Ports")} value={def.services.flatMap((s) => s.ports.map((p) => `${s.name} ${p.container}/${p.protocol} (${p.exposure === "internal" ? t("inside only") : p.exposure === "lan" ? t("local network") : t("public")})`)).join(", ") || "–"} />
                <Fact id="reach/devices" name={t("Devices")} value={def.devices.map((d) => d.kind).join(", ") || "–"} />
                <Fact id="reach/resources" name={t("Resources")} value={`${def.resources.cpus} CPU · ${def.resources.memory_mb} MB · ${def.resources.storage_gb} GB`} />
              </Facts>
            </div>
          </div>
        </Section>
      )}

      <Section id="variants" name={t("Variants")} sub={data.variants.length > 1 ? t("You choose the variant while installing; each says what it needs.") : undefined} flush>
        <List id="variants/list" name={t("Variants")} items={data.variants} idOf={(v) => v.adapter} nameOf={(v) => v.label} empty={t("Nothing is taken over from this source yet.")}>
          {(v) => (
            <div className="variant" data-testid="variant-row" data-chosen={v.adapter === shown?.adapter || undefined}>
              <div className="row between"><span><b>{v.label}</b>{v.part && <> <State tone="plain">{t("Only a part")}</State></>}</span><span className="row">{v.version} <State tone={TONE[v.status] ?? "plain"}>{status(v.status)}</State></span></div>
              {v.summary && <span className="small muted">{v.summary}</span>}
              <span className="small">{v.resources.cpus} CPU · {v.resources.memory_mb} MB · {v.resources.storage_gb} GB{v.devices.length ? ` · ${v.devices.join(", ").toUpperCase()}` : ""} · {egress(v.egress)}</span>
              <div className="row">
                {canAct && <Link id={`variants/list/${v.adapter}/install`} name={v.status === "draft" || v.status === "tested" ? t("Try it in a sandbox") : t("Install")} to={installPath(data.id, v.adapter)} small look="plain" />}
                {data.variants.length > 1 && <Button id={`variants/list/${v.adapter}/show`} name={t("What it may reach")} small look="quiet" effect="look" onPress={() => setChosen(v.adapter)} />}
                {isAdmin && v.status === "tested" && <Button id={`variants/list/${v.adapter}/approve`} name={t("Approve the adapter")} small effect="change" by="person" onPress={() => attempt(() => api.post(`/api/catalog/${encodeURIComponent(v.adapter)}/approve`, {}))} />}
              </div>
            </div>
          )}
        </List>
      </Section>

      {data.instances.filter((i) => i.environment === "production").map((i, _, all) => (
        <div key={i.workload} className="stack">
        {all.length > 1 && <h3>{i.name}</h3>}
        <AppVersions workload={i.workload} canAct={canAct} onAction={(action, extra) => flow.start(() => api.post<Job>(`/api/workloads/${i.workload}/actions`, { action, ...extra }))} />
        </div>
      ))}
    </>
  );
}
