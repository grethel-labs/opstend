import { Link } from "../elements";
import { useT, when, useLang } from "../lib";
import { Stations } from "../look/drawings";
import type { Instance, Update } from "./types";

/**
 * The update of one installed program on its tile: one state, one sentence, one button.
 * On a tile a long reason is cut after three lines (the whole text is its tooltip); `full` shows all of it.
 * `noFallback`: without a report and without an update to start, the button would only lead where
 * the tile's own button leads, so there is none. `id` is what the button is called below.
 */
export function UpdateBand({ id, instance, update, program, full, noFallback }: { id: string; instance: Instance; update: Update; program: string; full?: boolean; noFallback?: boolean }) {
  const t = useT();
  const lang = useLang();
  const heads: Record<Update["state"], string> = {
    available: t("Update {version} available", { version: update.version }),
    reviewing: t("Zorec is checking {version}", { version: update.version }),
    scheduled: t("Takeover of {version} planned", { version: update.version }),
    running: t("Takeover of {version} is running", { version: update.version }),
    taken_back: t("Update {version} was taken back", { version: update.version }),
    waits: t("{version} waits for you", { version: update.version }),
    failed: t("Update {version} failed", { version: update.version }),
  };
  const tone = { available: "info", reviewing: "info", scheduled: "ok", running: "info", taken_back: "warn", waits: "warn", failed: "bad" }[update.state];
  const review = update.review ? `/apps/${encodeURIComponent(instance.workload)}/updates/${encodeURIComponent(update.review)}` : null;
  const target = review ?? `/apps/${encodeURIComponent(instance.workload)}`;
  const button = update.state === "available" ? t("Update") : review ? (update.state === "reviewing" || update.state === "running" ? t("Follow") : t("Report")) : t("Details");
  const progress = update.step && update.steps ? t("Step {step} of {steps}", { step: update.step, steps: update.steps }) : null;
  // Only data of its own: the reasons, the progress and the time. The generic sentence (`text`) is never a second line.
  const detail = [...(update.reasons ?? []).map((r) => r.text), progress, update.scheduled_for ? when(update.scheduled_for, lang) : null].filter(Boolean).join(" · ");
  return (
    <div className={`update-band ${tone}`} data-testid="update-band" data-state={update.state} data-program={program}>
      <div>
        <b>{heads[update.state]}</b>
        {detail && <div className={`small band-detail${full ? "" : " clamp"}`} title={full ? undefined : detail}>{detail}</div>}
        {update.step && update.steps ? <Stations done={update.step - 1} total={update.steps} label={t("Way of the update")} /> : null}
      </div>
      {!(noFallback && update.state !== "available" && !review) && <Link id={id} name={button} to={target} small look="plain" />}
    </div>
  );
}
