// One public entry: where it leads, who may open it, and what OpsTend last saw.
import { useState } from "react";
import { api, type Job } from "../../api";
import { Pill } from "../../components/Pill";
import { Button, Link, Text, type ActionResult } from "../../elements";
import { useLang, useT, useTn } from "../../lib";
import { ChangeAccess, ChangePaths, ChangeSignIn, ChangeTargetCheck } from "./changes";
import { isLayer4, type PathMode, type PublicEntryRow, type Start } from "./types";
import { Way } from "./way";
import { Warning } from "./words";

export function PublicEntryLine({ id, row, external, start }: { id: string; row: PublicEntryRow; external?: boolean; start?: Start }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const s = row.status;
  const live = row.state === "live";
  const until = s.certificate_until ? new Date(s.certificate_until).toLocaleDateString(lang) : null;
  // As it was when OpsTend last looked: the same moment its sentence below speaks of.
  const expired = !!s.certificate_until && !!s.checked_at && Date.parse(s.certificate_until) <= Date.parse(s.checked_at);
  const layer4 = isLayer4(row);
  const signedIn = !layer4 && row.sign_in?.mode === "required";
  const [form, setForm] = useState<Record<string, boolean>>({});
  const toggle = (which: string) => setForm((f) => ({ ...f, [which]: !f[which] }));
  const close = (which: string) => () => setForm((f) => ({ ...f, [which]: false }));
  const overHttps = !layer4 && !external && row.upstream_https === true;
  const ruled = (mode: PathMode) => (row.paths ?? []).filter((r) => r.mode === mode).map((r) => r.path).join(", ");
  const undecided = row.undecided_paths ?? [];
  const where = row.endpoint?.kind === "guest" ? `/guests/${encodeURIComponent(row.endpoint.guest ?? "")}`
    : row.endpoint?.kind === "host" ? `/hosts/${encodeURIComponent(row.endpoint.host ?? "")}` : null;
  const make = (run: () => Promise<Job>) => (): Promise<ActionResult> => start!(run);
  const rules = [
    !row.public && row.access.length > 0 && t("only for {ranges}", { ranges: row.access.join(", ") }),
    signedIn && (row.sign_in?.groups.length ? t("sign-in first, only for {groups}", { groups: row.sign_in.groups.join(", ") }) : t("sign-in first")),
    ruled("blocked") && t("blocked: {paths}", { paths: ruled("blocked") }),
    ruled("sign_in") && (row.path_groups?.length ? t("sign-in only at {paths}, for {groups}", { paths: ruled("sign_in"), groups: row.path_groups.join(", ") }) : t("sign-in only at {paths}", { paths: ruled("sign_in") })),
  ].filter(Boolean).join(" · ");
  return (
    <div className="item small stack public-entry" data-testid={`entry-${layer4 ? `${row.protocol}-${row.public_port}` : row.hostname}`}>
      <div className="row between">
        <b className="mono public-name">
          {layer4 ? `${row.hostname}:${row.public_port} (${row.protocol?.toUpperCase()})`
            : live ? <Link id={`${id}/open`} name={row.hostname} href={`https://${row.hostname}`} /> : row.hostname}
        </b>
        {!live ? <Pill state="unknown">{t("withdrawn")}</Pill>
          : row.public && signedIn ? <Pill state="ok">{t("sign-in")}</Pill>
          : row.public ? <Pill state="warning">{t("open to everyone")}</Pill>
            : <Pill state="ok">{t("limited")}</Pill>}
      </div>
      {live && <Way id={id} row={row} external={external} />}
      {(row.still_served_by?.length ?? 0) > 0 && <Warning id={`${id}/lingering`} name={t("May still be served")} testid="still-served" said={t("{name} is not published, but may still be served by {entries}. OpsTend keeps trying to take it away.", { name: row.hostname, entries: row.still_served_by!.join(", ") })} />}
      {!live && (
        <span className="muted public-name">
          {row.workload_id ? <Link id={`${id}/target`} name={row.workload_name ?? row.workload_id} to={`/apps/${row.workload_id}`} />
            : where ? <Link id={`${id}/target`} name={row.target_name ?? row.target} to={where} /> : row.target_name ?? row.workload_name}
          {" · "}<span className="mono">{row.target}</span>
        </span>
      )}
      {rules && <span className="muted public-name">{rules}</span>}
      {live && undecided.length > 0 && <Warning id={`${id}/undecided`} name={t("Paths with a rule of their own")} testid="undecided-paths" said={t("Open under this name: {paths}. The application's adapter suggests blocking that; nobody has decided yet. Choose under Paths.", { paths: undecided.map((c) => `${c.path} (${c.label})`).join(", ") })} />}
      {overHttps && row.upstream_trust && row.upstream_trust.check !== "none" && <Text id={`${id}/checked`} name={t("Certificate of the target")} value={t("Certificate of the target: {how}", { how: row.target_check ?? "" })} quiet data-testid="target-check">{t("Certificate of the target: {how}", { how: row.target_check ?? "" })}</Text>}
      {overHttps && (!row.upstream_trust || row.upstream_trust.check === "none") && <Warning id={`${id}/checked`} name={t("Certificate of the target")} testid="target-check" said={row.upstream_trust ? t("The certificate of the target is not checked: somebody chose that.") : t("The certificate of the target is not checked, and nobody has decided yet. Choose under Target.")} />}
      {live && external && ruled("blocked") && <span>{t("It must refuse these paths itself: {paths}.", { paths: ruled("blocked") })}</span>}
      {live && external && <span>{t("Your reverse proxy must send {name} to {target}.", { name: row.hostname, target: row.target })}</span>}
      {live && !external && s.checked_at && (
        <span className="row public-seen">
          {s.dns_ok === true && <Pill state="ok">{t("DNS points to the entry")}</Pill>}
          {s.dns_ok === false && <Pill state="failed">{t("DNS does not point to the entry")}</Pill>}
          {s.serving && until && !expired && <Pill state="ok">{t("Certificate valid until {date}", { date: until })}</Pill>}
          {until && expired && <Pill state="failed">{t("Certificate expired on {date}", { date: until })}</Pill>}
          {s.serving && layer4 && <Pill state="ok">{t("forwarded by the entry's host")}</Pill>}
          {s.serving === false && <Pill state="failed">{t("does not answer")}</Pill>}
          {s.target_reached === false && <Pill state="failed">{t("target cannot be reached")}</Pill>}
          {s.requests != null && <span className="muted">{tn("{n} request since it was published", "{n} requests since it was published", s.requests, { n: s.requests })}</span>}
        </span>
      )}
      {live && !external && !s.checked_at && <span className="muted">{t("Not looked at yet.")}</span>}
      {live && s.serving && s.certificate_issuer && <span className="muted public-name">{row.certificate === "internal" ? t("Certificate from Caddy's own authority: devices must trust it.") : s.certificate_issuer}</span>}
      {live && s.note && <span className="muted public-name">{s.note}</span>}
      {live && s.error && <Warning id={`${id}/problem`} name={t("That did not work")} said={s.error} />}
      {start && (
        <div className="row public-actions">
          {live
            ? <span title={t("The name stops answering; the entry is kept and can be published again.")}>
              <Button id={`${id}/withdraw`} name={t("Withdraw")} small effect="change" call="POST /api/publications/{}/withdraw" onPress={make(() => api.post<Job>(`/api/publications/${row.id}/withdraw`))} />
            </span>
            : <Button id={`${id}/restore`} name={t("Publish again")} small effect="change" call="POST /api/publications/{}/restore" onPress={make(() => api.post<Job>(`/api/publications/${row.id}/restore`))} />}
          {live && !layer4 && !external && <Button id={`${id}/sign-in`} name={t("Sign-in")} small effect="look" onPress={() => toggle("signIn")} />}
          {!external && <Button id={`${id}/access`} name={t("Access")} small effect="look" onPress={() => toggle("access")} />}
          {!layer4 && <Button id={`${id}/paths`} name={t("Paths")} small effect="look" onPress={() => toggle("paths")} />}
          {overHttps && <Button id={`${id}/target-check`} name={t("Target")} small effect="look" onPress={() => toggle("target")} />}
          <Button id={`${id}/remove`} name={t("Remove")} small look="danger" effect="change" call="DELETE /api/publications/{}" onPress={make(() => api.del<Job>(`/api/publications/${row.id}`))} />
        </div>
      )}
      {start && form.signIn && <ChangeSignIn id={`${id}/change-sign-in`} row={row} start={start} onDone={close("signIn")} />}
      {start && form.access && <ChangeAccess id={`${id}/change-access`} row={row} start={start} onDone={close("access")} />}
      {start && form.target && <ChangeTargetCheck id={`${id}/change-target`} row={row} start={start} onDone={close("target")} />}
      {start && form.paths && <ChangePaths id={`${id}/change-paths`} row={row} external={external} start={start} onDone={close("paths")} />}
    </div>
  );
}
