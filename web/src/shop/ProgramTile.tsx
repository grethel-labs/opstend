import { RolePill } from "../components/ServiceRole";
import { Button, Link, Section, State, type ActionResult, type Tone } from "../elements";
import { behind } from "../jobs/way";
import { go, useCan, useLang, useT, useTn } from "../lib";
import { Stations } from "../look/drawings";
import { useCategoryName } from "./categories";
import { More } from "./More";
import { useSlotSetups } from "./slots";
import { installPath, programPath } from "./routes";
import { useInstanceState } from "./instanceState";
import { UpdateBand } from "./UpdateBand";
import type { Instance, Program } from "./types";

const TONE: Record<string, Tone> = { running: "ok", failed: "bad", stopped: "plain", expired: "plain" };
/** A job of these states is under way or waits: its way shows on the tile. */
const UNDER_WAY = ["awaiting_approval", "scheduled", "running", "verifying"];

/** The instance a tile speaks for: a production one first, else the first. */
export const mainInstance = (p: Program): Instance | undefined =>
  p.instances.find((i) => i.environment === "production") ?? p.instances[0];

export function useSignatureText() {
  const t = useT();
  return (s: "verified" | "unsigned" | "failed" | "not_checked") =>
    ({ verified: t("Signature verified"), unsigned: t("Not signed"), failed: t("Signature failed"), not_checked: t("Signature not checked") })[s];
}

export type TileActions = {
  promote: (workload: string) => Promise<ActionResult>;
  discard: (workload: string, name: string) => Promise<ActionResult>;
  remove: (instance: Instance) => Promise<ActionResult>;
  move: (instance: Instance) => Promise<ActionResult>;
  take: (program: Program) => Promise<ActionResult>;
};

/** One tile per program. Never more than one state, one mark and two buttons; the rest is behind "More". */
export function ProgramTile({ program: p, canAct, actions }: { program: Program; canAct: boolean; actions: TileActions }) {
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
  const id = `shop/${p.id}`;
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
  const job = inst?.job && UNDER_WAY.includes(inst.job.state) ? inst.job : null;
  const stateWord = inst && (idle ? <State tone="info">{state.label}</State>
    : sandbox ? <State tone="info">{until ?? t("Sandbox")}</State>
    : <State tone={TONE[inst.state] ?? "info"}>{t(inst.state)}</State>);
  const live = inst && !idle && !sandbox && ["running", "stopped"].includes(inst.state);
  return (
    <Section id={id} name={p.name} data-testid="program-tile" data-program={p.id} data-zorec={`program-${p.id}`}
      title={<Link id={`${id}/name`} name={p.name} to={programPath(p.id)} look="text" />} sub={meta} action={stateWord}>
      <div className="tile-body">
        {inst && p.system && <div><RolePill role="system" /></div>}
        <p>{p.description}</p>
        {inst ? (
          <>
            <div className="small muted">{idle && until ? `${until} · ` : ""}v{inst.version}{inst.host_name ? ` · ${inst.host_name}` : ""}{more > 0 ? ` · ${tn("{count} more instance", "{count} more instances", more)}` : ""}</div>
            {waiting && <div data-testid="waiting-mark"><State tone="info">{waiting}</State></div>}
            {job && <Stations done={behind(job.state)} total={4} label={t("Way of the job")} />}
            {update && update.u && <UpdateBand id={`${id}/update`} instance={update.i} update={update.u} program={p.id} noFallback={more === 0} />}
            <div className="row tile-actions">
              <Link id={`${id}/open`} name={idle && more === 0 ? state.jobLabel : t("Open")} small look="plain"
                to={more > 0 ? programPath(p.id) : idle ? state.jobHref.replace(/^#/, "") : `/apps/${encodeURIComponent(inst.workload)}`} />
              {canAct && idle && state.discardable && more === 0 && <Button id={`${id}/discard`} name={t("Discard")} small effect="change" onPress={() => actions.discard(inst.workload, inst.name)} />}
              {canAct && sandbox && inst.checks_passed && <Button id={`${id}/promote`} name={t("Take into operation")} small look="primary" effect="change" onPress={() => actions.promote(inst.workload)} />}
              {!idle && setups.filter((x) => !x.admin || isAdmin).slice(0, 1).map((x) => <Link key={x.slot} id={`${id}/setup-${x.slot}`} name={x.label} to={x.path} small look="plain" />)}
              {more === 0 && !idle && (
                <More>
                  <Link id={`${id}/about`} name={t("About this program")} to={programPath(p.id)} small look="quiet" />
                  <Button id={`${id}/backups`} name={t("Backups")} small look="quiet" effect="look" onPress={() => go(`/apps/${encodeURIComponent(inst.workload)}`)} />
                  {canAct && live && <Button id={`${id}/move`} name={t("Move to another host")} small look="quiet" effect="change" onPress={() => actions.move(inst)} />}
                  {canAct && <Button id={`${id}/remove`} name={t("Remove")} small look="danger" effect="change" onPress={() => actions.remove(inst)} />}
                </More>
              )}
            </div>
          </>
        ) : (
          <>
            <div className="small muted">{p.publisher ? `${p.publisher} · ` : ""}{noInternet && !p.found ? `${t("No internet")} · ` : ""}{p.found ? p.found.release.replace(/^v?/, "v") : `v${p.version}`}{p.found && ` · ${signatureText(p.found.signature)}`}</div>
            {waiting && !mark && <div data-testid="waiting-mark"><State tone="info">{waiting}</State></div>}
            {mark && <div><State tone={p.mark === "draft" ? "warn" : "info"}>{mark}</State></div>}
            <div className="row tile-actions">
              {canAct && p.found && p.found.problems.length === 0 && <Button id={`${id}/take`} name={t("Try it in a sandbox")} small look="primary" effect="change" by="person" onPress={() => actions.take(p)} />}
              {canAct && !p.found && !entry && <Link id={`${id}/install`} name={p.status === "draft" || p.status === "tested" ? t("Try it in a sandbox") : t("Install")} to={installPath(p.id)} small look="primary" />}
              {setups.filter((x) => !x.admin || isAdmin).map((x) => <Link key={x.slot} id={`${id}/setup-${x.slot}`} name={x.label} to={x.path} small look={entry ? "primary" : "plain"} />)}
              {!setups.some((x) => !x.admin || isAdmin) && <Link id={`${id}/details`} name={t("Details")} to={programPath(p.id)} small look="plain" />}
            </div>
          </>
        )}
      </div>
    </Section>
  );
}
