import { useState } from "react";
import { api } from "../api";
import { Button, Fact, Facts, Link, SaveBand, Section, Setting, Switch, type ActionResult } from "../elements";
import { useCan, useT, useTn } from "../lib";

/** Where an adapter's images are built from, when it builds any from source. */
export type SourceBuildSpec = { repository: string; commit: string; version: string | null; egress_hosts: string[] };
/** The opt-in license report of one image, bound to its ID (see opstend.security.licenses). */
export type LicenseReport = {
  status: "complete" | "incomplete"; image_id: string; scope: string; reason?: string; unknown?: number;
  counts?: Record<string, number>; licenses: { license: string; category: string; package: string; file: string }[];
  policy?: { deny: string[]; violated: boolean; violations: { license: string; package: string }[] } | null;
};

/** A setting of an image or a line of its Containerfile that a rule dislikes (see opstend.security.imagechecks). */
export type CheckedSetting = { id: string; title: string; severity: string; resolution: string; instruction: string; line?: string; deployment?: string };

function settings(list: CheckedSetting[] | null | undefined, error: string | null | undefined, what: string, t: (s: string, p?: Record<string, unknown>) => string): string {
  if (!list) return t("{what} not checked: {reason}", { what, reason: error || t("no answer") });
  if (list.length === 0) return t("{what}: nothing found", { what });
  return `${what}: ` + list.map((x) => `${x.id} ${x.title}${x.line ? ` (${t("line {line}", { line: x.line })})` : ""}${x.deployment === "overridden" ? ` - ${t("overridden by deployment")}` : x.deployment === "limited" ? ` - ${t("limited by deployment")}` : ""}`).join("; ");
}

/** What OpsTend recorded about an image it built (see opstend.builder.image.BuiltImage). */
export type BuiltRecord = {
  image: string; image_id: string; commit: string; version: string | null; source_sha256: string;
  allowed: string[]; reached: string[]; components: number | null; vulnerabilities: Record<string, number>; scan_error: string | null;
  secrets?: { rule: string; title: string; severity: string; location: string }[] | null; checks_error?: string | null;
  config?: CheckedSetting[] | null; config_error?: string | null; containerfile_checks?: CheckedSetting[] | null; containerfile_error?: string | null;
  licenses?: LicenseReport | null;
};

export function sourceLine(build: SourceBuildSpec): string {
  return `${build.repository.replace("https://github.com/", "")} @ ${build.commit.slice(0, 12)}${build.version ? ` (${build.version})` : ""}`;
}

/** The build of an adapter's images: what is built, what it may reach, what came out. */
export function SourceBuildCard({ adapterId, build, built, onSaved }: { adapterId: string; build: SourceBuildSpec; built: BuiltRecord[]; onSaved: () => void }) {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const [hosts, setHosts] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [extended, setExtended] = useState(false);
  const base = `catalog/${adapterId}/build`;
  const changed = hosts !== null && hosts.join("\n") !== build.egress_hosts.join("\n") ? 1 : 0;
  async function call(work: () => Promise<unknown>): Promise<ActionResult> {
    setError(null);
    try {
      await work();
      onSaved();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  const askLicenses = (imageId: string) => call(() => api.post(`/api/images/${encodeURIComponent(imageId)}/licenses`, { extended, deny: [] }));
  const save = () => call(async () => {
    await api.put(`/api/catalog/${encodeURIComponent(adapterId)}/build-hosts`, { hosts: (hosts ?? []).flatMap((h) => h.split(/[\s,]+/)).filter(Boolean) });
    setHosts(null);
  });
  return (
    <Section id={base} name={t("Built from source")} sub={t("OpsTend builds the image itself on the host it goes to, sealed in: no access to the host or your network, only the hosts below through its outbound proxy.")}>
      <Facts>
        <Fact id={`${base}/source`} name={t("Source")} value={sourceLine(build)}><Link id={`${base}/source/open`} name={sourceLine(build)} href={`${build.repository}/tree/${build.commit}`} look="plain" /></Fact>
        <Fact id={`${base}/reach`} name={t("The build may reach")} value={build.egress_hosts.join(", ") || t("Nothing")} />
        {built.map((b) => (
          <Fact key={b.image_id} id={`${base}/image-${b.image_id.slice(7, 19)}`} name={t("Image built")} value={b.image_id.slice(0, 19)}>
            <span className="mono">{b.image_id.slice(0, 19)}</span>
            {" · "}{t("reached: {hosts}", { hosts: b.reached.join(", ") || t("Nothing") })}
            {b.components !== null && <>{" · "}{tn("{count} component", "{count} components", b.components)}</>}
            {" · "}{b.scan_error || tn("{count} known vulnerability", "{count} known vulnerabilities", Object.values(b.vulnerabilities).reduce((a, c) => a + c, 0))}
            {" · "}{b.secrets == null
              ? t("Secrets not checked: {reason}", { reason: b.checks_error || t("no answer") })
              : b.secrets.length === 0
                ? t("No embedded secrets")
                : tn("{count} embedded secret", "{count} embedded secrets", b.secrets.length) + ": " + b.secrets.map((x) => `${x.title} (${x.location})`).join(", ")}
            <br />{settings(b.containerfile_checks, b.containerfile_error, t("Containerfile"), t)}
            <br />{settings(b.config, b.config_error, t("Image settings"), t)}
            <br />{b.licenses
              ? b.licenses.status === "complete"
                ? t("Licenses ({scope}, image {id}): {known} found, {unknown} unknown", { scope: b.licenses.scope === "packages" ? t("packages") : t("packages and loose files"), id: b.licenses.image_id.slice(0, 12), known: b.licenses.licenses.length - (b.licenses.unknown ?? 0), unknown: b.licenses.unknown ?? 0 })
                  + ": " + Object.entries(b.licenses.counts ?? {}).filter(([, n]) => n > 0).map(([c, n]) => `${c} ${n}`).join(", ")
                : t("License report incomplete: {reason}", { reason: b.licenses.reason ?? "" })
              : t("No license report")}
            {isAdmin && <> <Button id={`${base}/image-${b.image_id.slice(7, 19)}/licenses`} name={t("Make a license report")} small look="quiet" effect="change" call="POST /api/images/{}/licenses" onPress={() => askLicenses(b.image_id)} /></>}
          </Fact>
        ))}
      </Facts>
      {isAdmin && <Setting id={`${base}/hosts`} name={t("Hosts the build may reach, one per line")} type="list" field="build-hosts" value={hosts ?? build.egress_hosts} onChange={setHosts} />}
      {isAdmin && built.length > 0 && <Switch id={`${base}/loose-files`} name={t("License reports also look at loose files (slower)")} field="licenses-files" on={extended} onChange={setExtended} />}
      {error && <div className="banner warn small">{error}</div>}
      <SaveBand id={`${base}/band`} changes={changed} values={hosts} save={t("Save")} onSave={save} onDiscard={() => { setHosts(null); setError(null); }} />
    </Section>
  );
}
