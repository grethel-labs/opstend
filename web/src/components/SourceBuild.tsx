import { useState } from "react";
import { api } from "../api";
import { useCan, useT, useTn } from "../lib";
import { Card } from "./ui";

/** Where an adapter's images are built from, when it builds any from source. */
export type SourceBuildSpec = { repository: string; commit: string; version: string | null; egress_hosts: string[] };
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
};

export function sourceLine(build: SourceBuildSpec): string {
  return `${build.repository.replace("https://github.com/", "")} @ ${build.commit.slice(0, 12)}${build.version ? ` (${build.version})` : ""}`;
}

/** The build of an adapter's images: what is built, what it may reach, what came out. */
export function SourceBuildCard({ adapterId, build, built, onSaved }: { adapterId: string; build: SourceBuildSpec; built: BuiltRecord[]; onSaved: () => void }) {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  async function save() {
    setError(null);
    try {
      const hosts = (text ?? "").split(/[\s,]+/).map((h) => h.trim()).filter(Boolean);
      await api.put(`/api/catalog/${encodeURIComponent(adapterId)}/build-hosts`, { hosts });
      setText(null);
      onSaved();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <Card title={t("Built from source")} sub={t("OpsTend builds the image itself on the host it goes to, sealed in: no access to the host or your network, only the hosts below through its outbound proxy.")}>
      <div className="table-wrap" tabIndex={0}><table><tbody>
        <tr><td className="muted">{t("Source")}</td><td className="mono" style={{ overflowWrap: "anywhere" }}><a href={`${build.repository}/tree/${build.commit}`} target="_blank" rel="noreferrer">{sourceLine(build)}</a></td></tr>
        <tr><td className="muted">{t("The build may reach")}</td><td style={{ overflowWrap: "anywhere" }}>{build.egress_hosts.join(", ") || t("Nothing")}</td></tr>
        {built.map((b) => (
          <tr key={b.image_id}><td className="muted">{t("Image built")}</td><td style={{ overflowWrap: "anywhere" }}>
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
          </td></tr>
        ))}
      </tbody></table></div>
      {isAdmin && (text === null
        ? <div className="row" style={{ marginTop: 8 }}><button className="btn" onClick={() => setText(build.egress_hosts.join("\n"))}>{t("Change what the build may reach")}</button></div>
        : <div className="stack" style={{ marginTop: 8 }}>
          <label className="lbl">{t("Hosts the build may reach, one per line")}
            <textarea className="field mono" name="build-hosts" rows={4} value={text} onChange={(e) => setText(e.target.value)} /></label>
          <div className="row"><button className="btn primary" onClick={save}>{t("Save")}</button><button className="btn ghost" onClick={() => setText(null)}>{t("Cancel")}</button></div>
        </div>)}
      {error && <div className="banner warn small" style={{ marginTop: 8 }}>{error}</div>}
    </Card>
  );
}
