// What can be changed on a live entry, each as a job of its own.
import { useState, type FormEvent } from "react";
import { api, type Job } from "../../api";
import { Button, type ActionResult } from "../../elements";
import { useT } from "../../lib";
import { AccessChoice, asksSignIn, keyed, PathsChoice, sent, SignInChoice, TargetCheckChoice, type Rule, type TargetCheck } from "./choices";
import { ADMIN_PORTS, isLayer4, words, type PublicEntryRow, type SignInState, type Start } from "./types";

type Props = { id: string; row: PublicEntryRow; start: Start; onDone: () => void };

/** The form of one change: Prepare makes the job and closes the form, Cancel only closes it. */
function Change({ id, testid, onDone, prepare, blocked = false, children }: {
  id: string; testid: string; onDone: () => void; prepare: () => Promise<ActionResult>; blocked?: string | false; children: React.ReactNode;
}) {
  const t = useT();
  const run = async () => { onDone(); return prepare(); };
  return (
    <form className="stack public-change" data-testid={testid} onSubmit={(e: FormEvent) => { e.preventDefault(); void run(); }}>
      {children}
      <div className="row">
        <Button id={`${id}/prepare`} name={t("Prepare")} look="primary" small effect="change" submit disabled={blocked} onPress={run} />
        <Button id={`${id}/cancel`} name={t("Cancel")} small effect="look" onPress={onDone} />
      </div>
    </form>
  );
}

/** Another sign-in in front of a live web entry. */
export function ChangeSignIn({ id, row, start, onDone }: Props) {
  const [choice, setChoice] = useState<SignInState>(row.sign_in ?? { mode: "none", groups: [] });
  return (
    <Change id={id} testid="change-sign-in" onDone={onDone} prepare={() => start(() => api.put<Job>(`/api/publications/${row.id}/sign-in`, choice))}>
      <SignInChoice id={id} value={choice} onChange={setChoice} field={`sign-in-${row.id}`} />
    </Change>
  );
}

/** Other address ranges that may open a published name, or everyone. Shows who may open it
 * before and after; the same choices as publishing are asked again. */
export function ChangeAccess({ id, row, start, onDone }: Props) {
  const t = useT();
  const layer4 = isLayer4(row);
  const guarded = !layer4 && row.sign_in?.mode === "required";
  const [limited, setLimited] = useState(row.access.length > 0);
  const [ranges, setRanges] = useState(row.access.join(", "));
  const [openChoice, setOpenChoice] = useState(false);
  const [adminChoice, setAdminChoice] = useState(false);
  const after = limited ? words(ranges) : [];
  const port = row.endpoint?.port ?? row.port ?? 0;
  const admin = ADMIN_PORTS.includes(port) && !limited && !guarded;
  const who = (list: string[]) => list.length ? t("only {ranges}", { ranges: list.join(", ") }) : t("everyone");
  const unconfirmed = (layer4 && !limited && !openChoice) || (admin && !adminChoice);
  return (
    <Change id={id} testid="change-access" onDone={onDone} blocked={unconfirmed && t("Tick the box above first.")}
      prepare={() => start(() => api.put<Job>(`/api/publications/${row.id}/access`, {
        access: after, open_to_everyone: layer4 && !limited && openChoice, admin_port_ok: admin && adminChoice,
      }))}>
      <AccessChoice id={id} field={`access-${row.id}`} radio={`access-${row.id}-mode`} limited={limited} onLimited={setLimited} ranges={ranges} onRanges={setRanges} rangesExample="198.51.100.0/24, 10.213.0.0/24"
        open={layer4 ? { on: openChoice, set: setOpenChoice } : null} admin={admin ? { on: adminChoice, set: setAdminChoice, port } : null} />
      <div className="stack small" data-testid="access-before-after">
        <span>{t("Before: {who}", { who: who(row.access) })}</span>
        <span>{t("After: {who}", { who: who(after) })}</span>
        {!limited && !layer4 && !guarded && <span className="muted">{t("Nobody is asked to sign in in front of it.")}</span>}
      </div>
    </Change>
  );
}

/** Which paths of a published name are blocked, or ask for sign-in. */
export function ChangePaths({ id, row, external, start, onDone }: Props & { external?: boolean }) {
  const undecided = row.undecided_paths ?? [];
  const [rules, setRules] = useState<Rule[]>(keyed([...(row.paths ?? []), ...undecided.map((c) => ({ path: c.path, mode: "blocked" as const }))]));
  const [groups, setGroups] = useState(row.path_groups ?? []);
  return (
    <Change id={id} testid="change-paths" onDone={onDone}
      prepare={() => start(() => api.put<Job>(`/api/publications/${row.id}/paths`, { paths: sent(rules), path_groups: asksSignIn(rules) ? groups : [] }))}>
      <PathsChoice id={id} rules={rules} onRules={setRules} groups={groups} onGroups={setGroups} closed={undecided}
        askable={!external && row.sign_in?.mode !== "required"} field={`paths-${row.id}`} />
    </Change>
  );
}

/** How the certificate of a target that speaks HTTPS is checked. */
export function ChangeTargetCheck({ id, row, start, onDone }: Props) {
  const [check, setCheck] = useState<TargetCheck>({ check: row.upstream_trust?.check === "none" ? "none" : "verify", authority: "" });
  return (
    <Change id={id} testid="change-target-check" onDone={onDone}
      prepare={() => start(() => api.put<Job>(`/api/publications/${row.id}/target-certificate`, { check: check.check, authority: check.check === "verify" ? check.authority : "" }))}>
      <TargetCheckChoice id={id} value={check} onChange={setCheck} field={`target-${row.id}`} />
    </Change>
  );
}
