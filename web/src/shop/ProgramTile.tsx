import { RolePill } from "../components/ServiceRole";
import { Pill } from "../components/ui";
import { href, useCan, useLang, useT, useTn } from "../lib";
import { useCategoryName } from "./categories";
import { useSlotSetups } from "./slots";
import { installPath, programPath } from "./routes";
import { useInstanceState } from "./instanceState";
import { UpdateBand } from "./UpdateBand";
import type { Instance, Program } from "./types";

const STATE: Record<string, string> = { "backing-up": "verifying", restoring: "verifying", updating: "verifying", moving: "verifying", running: "ok", testing: "scheduled", deploying: "verifying", failed: "failed", stopped: "stopped", draft: "previewed", expired: "unknown" };

/** The instance a tile speaks for: a production one first, else the first. */
export const mainInstance = (p: Program): Instance | undefined =>
  p.instances.find((i) => i.environment === "production") ?? p.instances[0];

export function useSignatureText() {
  const t = useT();
  return (s: "verified" | "unsigned" | "failed" | "not_checked") =>
    ({ verified: t("Signature verified"), unsigned: t("Not signed"), failed: t("Signature failed"), not_checked: t("Signature not checked") })[s];
}

/** One tile per program. Never more than one state, one mark and two buttons. */
export function ProgramTile({ program: p, canAct, onPromote, onTake, onDiscard }: { program: Program; canAct: boolean; onPromote?: (workload: string) => void; onDiscard?: (workload: string) => void; onTake?: (p: Program) => void }) {
  const t = useT();
  const tn = useTn();
  const categoryName = useCategoryName();
  const setups = useSlotSetups()(p);
  const isAdmin = useCan("admin");
  const noInternet = p.variants.length > 0 && p.variants.every((v) => v.egress === "none");
  const entry = setups.some((x) => x.replacesInstall);
  const signatureText = useSignatureText();
  const lang = useLang();
  const inst = mainInstance(p);
  const programHref = href(programPath(p.id));
  const more = p.instances.length - 1;
  // Of the open updates the most urgent one shows (the server orders them, see the design).
  const update = p.instances.map((i) => ({ i, u: i.update })).find((x) => x.u !== null);
  const sandbox = inst?.environment === "sandbox";
  const state = useInstanceState()(inst ?? ({ workload: "", state: "running" } as Instance));
  const idle = inst !== undefined && state.notRunning;
  const clock = inst?.expires_at ? new Date(inst.expires_at).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" }) : null;
  // A draft has not started: its time says when it is cleared away, not when a running sandbox ends.
  const until = sandbox && clock ? (idle ? t("Cleared away at {time} if not started", { time: clock }) : t("Sandbox until {time}", { time: clock })) : null;
  const variant = inst?.variant ? p.variants.find((v) => v.adapter === inst.variant)?.label : null;
  const meta = [categoryName(p.category), variant].filter(Boolean).join(" · ");
  const w = p.waiting;
  const waiting = w ? { waits: t("Version {version} waits for an administrator", { version: w.version }), found: t("Version {version} published", { version: w.version }),
    tested: t("Version {version} tested, waits for approval", { version: w.version }), draft: t("Version {version} waits for its sandbox", { version: w.version }) }[w.status] ?? null : null;
  const mark = p.mark === "new" ? t("New") : p.mark === "draft" ? t("Draft: sandbox only") : p.mark === "tested" ? t("Tested: waits for approval") : null;
  return (
    <article className="card app-card program-tile" data-testid="program-tile" data-program={p.id} data-zorec={`program-${p.id}`}>
      <div className="head">
        <span className={`glyph role-${p.system ? "system" : "app"}`} aria-hidden="true">{p.name.slice(0, 2)}</span>
        <div className="grow">
          <b><a href={programHref}>{p.name}</a></b>
          <div className="small muted">{meta}</div>
        </div>
        {inst && (idle
          ? <Pill state="scheduled">{state.label}</Pill>
          : sandbox
          ? <Pill state="scheduled">{until ?? t("Sandbox")}</Pill>
          : <Pill state={STATE[inst.state] ?? inst.state}>{t(inst.state)}</Pill>)}
      </div>
      {inst && p.system && <div><RolePill role="system" /></div>}
      <p>{p.description}</p>
      {inst ? (
        <>
          <div className="small muted">{idle && until ? `${until} · ` : ""}v{inst.version}{inst.host_name ? ` · ${inst.host_name}` : ""}{more > 0 ? ` · ${tn("{count} more instance", "{count} more instances", more)}` : ""}</div>
          {waiting && <div><span className="pill plain info" data-testid="waiting-mark">{waiting}</span></div>}
          {update && update.u && <UpdateBand instance={update.i} update={update.u} program={p.id} noFallback={more === 0} />}
          <div className="row">
            <a className="btn small" href={more > 0 ? programHref : idle ? state.jobHref : href(`/apps/${encodeURIComponent(inst.workload)}`)}>{idle && more === 0 ? state.jobLabel : t("Open")}</a>
            {canAct && idle && state.discardable && more === 0 && onDiscard && <button className="btn small" onClick={() => onDiscard(inst.workload)}>{t("Discard")}</button>}
            {canAct && sandbox && inst.checks_passed && onPromote && <button className="btn small primary" onClick={() => onPromote(inst.workload)}>{t("Take into operation")}</button>}
            {!idle && setups.filter((x) => !x.admin || isAdmin).slice(0, 1).map((x) => <a key={x.slot} className="btn small" href={href(x.path)}>{x.label}</a>)}
          </div>
        </>
      ) : (
        <>
          <div className="small muted">{p.publisher ? `${p.publisher} · ` : ""}{noInternet && !p.found ? `${t("No internet")} · ` : ""}{p.found ? p.found.release.replace(/^v?/, "v") : `v${p.version}`}{p.found && ` · ${signatureText(p.found.signature)}`}</div>
          {waiting && !mark && <div><span className="pill plain info" data-testid="waiting-mark">{waiting}</span></div>}
          {mark && <div><span className={`pill plain ${p.mark === "new" ? "info" : p.mark === "draft" ? "warn" : "info"}`}>{mark}</span></div>}
          <div className="row">
            {canAct && p.found && p.found.problems.length === 0 && onTake && <button className="btn small primary" onClick={() => onTake(p)}>{t("Try it in a sandbox")}</button>}
            {canAct && !p.found && !entry && <a className="btn small primary" href={href(installPath(p.id))}>{p.status === "draft" || p.status === "tested" ? t("Try it in a sandbox") : t("Install")}</a>}
            {setups.filter((x) => !x.admin || isAdmin).map((x) => <a key={x.slot} className={`btn small${entry ? " primary" : ""}`} href={href(x.path)}>{x.label}</a>)}
            {!setups.some((x) => !x.admin || isAdmin) && <a className="btn small" href={programHref}>{t("Details")}</a>}
          </div>
        </>
      )}
    </article>
  );
}
