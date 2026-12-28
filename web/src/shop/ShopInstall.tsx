import { useState } from "react";
import { Loading } from "../components/Loading";
import { Button, Choice, Link, Section } from "../elements";
import { useCan, useData, useRoute, useT } from "../lib";
import { InstallWizard } from "./InstallWizard";
import { installPath, programPath, shopPath } from "./routes";
import { Redirect } from "./Redirect";
import type { Overview, ProgramDetail } from "./types";
import { Way } from "./Way";

type Fit = { variants: { adapter: string; fits: string[]; reasons: { host: string; text: string }[] }[]; recommended: string | null };

/** Installing a program: the variant (only when there are several), then the wizard. */
export function ShopInstall({ id }: { id: string }) {
  const t = useT();
  const canAct = useCan("operator");
  const { params } = useRoute();
  const direct = params.get("pending") === "1" || params.get("assessment") !== null || params.get("kept") !== null;
  const { data: program, error } = useData<ProgramDetail>(direct ? null : `/api/apps/programs/${encodeURIComponent(id)}`, []);
  // An old address names an adapter: it opens its program with that variant chosen.
  const { data: overview } = useData<Overview>(!direct && error ? "/api/apps/overview" : null, []);
  const { data: fit } = useData<Fit>(canAct && !direct ? `/api/apps/programs/${encodeURIComponent(id)}/fit` : null, []);
  const [picked, setPicked] = useState<string | null>(params.get("variant"));
  const [confirmed, setConfirmed] = useState(params.get("variant") !== null);

  // An address with an adapter id (old links, a waiting version, an assessment, kept data) installs that adapter.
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
  const option = (v: ProgramDetail["variants"][number]) => {
    const f = info(v.adapter);
    const needs = `${v.resources.cpus} CPU · ${v.resources.memory_mb} MB${v.devices.length ? ` · ${v.devices.join(", ").toUpperCase()}` : ""} · ${v.egress === "none" ? t("No internet") : v.egress === "internet" ? t("Internet") : t("Selected hosts")}`;
    return {
      value: v.adapter, name: v.label,
      help: <>
        {v.adapter === recommended && <span className="pill ok plain">{t("Recommended")}</span>}
        {v.part && <span className="pill plain">{t("Only a part")}</span>}
        {v.summary && <span> {v.summary}</span>}
        <span> {needs}</span>
        {f && <span> {f.fits.length > 0 ? t("Fits: {hosts}", { hosts: f.fits.join(", ") }) : f.reasons.map((r) => `${r.host}: ${r.text}`).join("; ") || t("Fits no host yet.")}</span>}
      </>,
    };
  };
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="install/applications" name={t("Applications")} to={shopPath()} /> · <Link id="install/program" name={program.name} to={programPath(program.id)} /></div>
          <h1>{t("Install {name}", { name: program.name })}</h1>
          <p className="muted">{program.description}</p>
        </div>
      </div>
      <Way names={[t("Variant"), t("Settings"), t("Where and how"), t("Check")]} step={0} />
      <Section id="install/variants" name={t("Variant")} sub={t("Each variant says which hosts it fits and what it needs.")}>
        <div className="stack" data-testid="variant-step">
          {fit && !fit.recommended && fit.variants.every((v) => v.fits.length === 0) && <div className="banner warn" data-testid="no-fit">{t("No variant fits a host of this fleet yet. Each line says why.")}</div>}
          <Choice id="install/variant" name={t("Variant")} labelHidden look="list" field="variant" value={adapter} onChange={setPicked}
            options={[...variants.filter((v) => !v.part), ...variants.filter((v) => v.part)].map(option)} />
        </div>
      </Section>
      <div className="app-step-bar">
        <Link id="install/back" name={t("Back")} to={programPath(program.id)} look="quiet" />
        <Button id="install/next" name={t("Next")} look="primary" effect="look" onPress={async () => { setConfirmed(true); return { ok: true }; }} />
      </div>
    </>
  );
}
