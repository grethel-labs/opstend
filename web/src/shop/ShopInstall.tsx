import { useState } from "react";
import { Card, Loading } from "../components/ui";
import { href, useCan, useData, useRoute, useT } from "../lib";
import { InstallWizard } from "../pages/Apps";
import { installPath, programPath, shopPath } from "./routes";
import { Redirect } from "./Redirect";
import type { Overview, ProgramDetail } from "./types";

type Fit = { variants: { adapter: string; fits: string[]; reasons: { host: string; text: string }[] }[]; recommended: string | null };

/** Installing a program: the variant (only when there are several), then the wizard. */
export function ShopInstall({ id }: { id: string }) {
  const t = useT();
  const canAct = useCan("operator");
  const { params } = useRoute();
  const direct = params.get("pending") === "1" || params.get("assessment") !== null;
  const { data: program, error } = useData<ProgramDetail>(direct ? null : `/api/apps/programs/${encodeURIComponent(id)}`, []);
  // An old address names an adapter: it opens its program with that variant chosen.
  const { data: overview } = useData<Overview>(!direct && error ? "/api/apps/overview" : null, []);
  const { data: fit } = useData<Fit>(canAct && !direct ? `/api/apps/programs/${encodeURIComponent(id)}/fit` : null, []);
  const [picked, setPicked] = useState<string | null>(params.get("variant"));
  const [confirmed, setConfirmed] = useState(params.get("variant") !== null);

  // An address with an adapter id (old links, a waiting version, an assessment) installs that adapter.
  if (direct) return <InstallWizard adapterId={params.get("variant") ?? id} />;
  if (!program) {
    if (!error) return <Loading />;
    if (!overview) return <Loading />;
    const owner = overview.programs.find((p) => p.variants.some((v) => v.adapter === id));
    return owner ? <Redirect to={installPath(owner.id, id)} /> : <InstallWizard adapterId={id} />;
  }

  const variants = [...program.variants].sort((a, b) => a.order - b.order);
  if (variants.length <= 1) return <InstallWizard adapterId={variants[0]?.adapter ?? id} />;

  // What is preselected may be a guess; "Recommended" is only said when the API found a host that fits.
  const recommended = fit?.recommended ?? null;
  const adapter = picked ?? recommended ?? variants.find((v) => !v.part)?.adapter ?? variants[0].adapter;
  if (confirmed) return <InstallWizard key={adapter} adapterId={adapter} shop={{ hasVariant: true, onVariant: () => setConfirmed(false) }} />;

  const info = (a: string) => fit?.variants.find((v) => v.adapter === a);
  const row = (v: ProgramDetail["variants"][number]) => {
    const f = info(v.adapter);
    return (
      <label key={v.adapter} className="choice" data-testid="variant-choice">
        <input type="radio" name="variant" checked={adapter === v.adapter} onChange={() => setPicked(v.adapter)} />
        <span>
          <b>{v.label}{v.adapter === recommended && <> <span className="pill ok plain">{t("Recommended")}</span></>}</b>
          {v.summary && <span className="small muted">{v.summary}</span>}
          <span className="small muted">{v.resources.cpus} CPU · {v.resources.memory_mb} MB{v.devices.length ? ` · ${v.devices.join(", ").toUpperCase()}` : ""} · {v.egress === "none" ? t("No internet") : v.egress === "internet" ? t("Internet") : t("Selected hosts")}</span>
          {f && (f.fits.length > 0
            ? <span className="small">{t("Fits: {hosts}", { hosts: f.fits.join(", ") })}</span>
            : <span className="small muted">{f.reasons.map((r) => `${r.host}: ${r.text}`).join("; ") || t("Fits no host yet.")}</span>)}
        </span>
      </label>
    );
  };
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href(shopPath())}>{t("Applications")}</a> · <a href={href(programPath(program.id))}>{program.name}</a></div>
          <h1>{t("Install {name}", { name: program.name })}</h1>
          <p className="muted">{program.description}</p>
        </div>
      </div>
      <div className="steps-bar" role="list">
        {[t("Variant"), t("Settings"), t("Where and how"), t("Check")].map((s, i) => <span key={s} role="listitem" aria-current={i === 0 ? "step" : undefined}>{i + 1}. {s}</span>)}
      </div>
      <Card title={t("Variant")} sub={t("Each variant says which hosts it fits and what it needs.")}>
        <div className="stack" data-testid="variant-step">
          {fit && !fit.recommended && fit.variants.every((v) => v.fits.length === 0) && <div className="banner warn" data-testid="no-fit">{t("No variant fits a host of this fleet yet. Each line says why.")}</div>}
          {variants.filter((v) => !v.part).map(row)}
          {variants.some((v) => v.part) && <h3>{t("Only a part")}</h3>}
          {variants.filter((v) => v.part).map(row)}
        </div>
      </Card>
      <div className="row between">
        <a className="btn" href={href(programPath(program.id))}>{t("Back")}</a>
        <button className="btn primary" onClick={() => setConfirmed(true)}>{t("Next")}</button>
      </div>
    </>
  );
}
