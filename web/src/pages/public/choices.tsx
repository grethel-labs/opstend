// The questions asked when something is published, and again when it is changed: who may open
// it, which paths, which sign-in, how the target's certificate is checked.
import { useState } from "react";
import { Loading } from "../../components/Loading";
import { Pill } from "../../components/Pill";
import { Button, Choice, Field, Switch, Text } from "../../elements";
import { useData, useT } from "../../lib";
import { words, type Check, type ClosedPath, type PathMode, type PathRule, type SignInGroups, type SignInState } from "./types";

/** Everyone, or some address ranges; a port open to the whole internet, or one that
 * administers a machine, only on a second, knowing yes. */
export function AccessChoice({ id, field, radio = `${field}-access`, limited, onLimited, ranges, onRanges, rangesExample, open, admin }: {
  /** `field` begins the names of the form's fields; `radio` is the name of the question itself. */
  id: string; field: string; radio?: string; limited: boolean; onLimited: (v: boolean) => void; ranges: string; onRanges: (v: string) => void; rangesExample: string;
  open?: { on: boolean; set: (v: boolean) => void } | null; admin?: { on: boolean; set: (v: boolean) => void; port: number } | null;
}) {
  const t = useT();
  return (
    <>
      <Choice id={`${id}/access`} name={t("Who may open it?")} look="list" field={radio} value={limited ? "limited" : "everyone"} onChange={(v) => onLimited(v === "limited")}
        options={[{ value: "everyone", name: t("Everyone who knows the name") }, { value: "limited", name: t("Only these address ranges") }]} />
      {limited && <Field id={`${id}/ranges`} name={t("Address ranges")} labelHidden mono field={`${field}-ranges`} placeholder={rangesExample} value={ranges} onChange={onRanges} required />}
      {open && !limited && <Switch id={`${id}/open`} name={t("Yes, this port is open to everyone on the internet.")} field={`${field}-open`} on={open.on} onChange={open.set} />}
      {admin && <Switch id={`${id}/admin`} name={t("Port {port} administers a machine. Yes, publish it to everyone without a sign-in in front.", { port: admin.port })} field={`${field}-admin`} on={admin.on} onChange={admin.set} />}
    </>
  );
}

export type TargetCheck = { check: "verify" | "none"; authority: string };
export function TargetCheckChoice({ id, value, onChange, field }: { id: string; value: TargetCheck; onChange: (v: TargetCheck) => void; field: string }) {
  const t = useT();
  return (
    <>
      <Choice id={`${id}/check`} name={t("Certificate of the target")} look="list" field={field} value={value.check} onChange={(check) => onChange({ ...value, check: check as TargetCheck["check"] })}
        options={[{ value: "verify", name: t("Check it: OpsTend reads it now, and the preview shows its fingerprint") },
          { value: "none", name: t("Do not check it: whoever answers at this address in the network gets the requests") }]} />
      {value.check === "verify" && (
        <Field id={`${id}/authority`} name={t("Certificate of the authority that issues it (PEM, optional)")} mono lines={3} field={`${field}-authority`}
          value={value.authority} onChange={(authority) => onChange({ ...value, authority })} help={t("With it, a renewed certificate needs no new confirmation.")} />
      )}
    </>
  );
}

/** A rule as it is edited: `key` stays while its path is typed. */
export type Rule = PathRule & { key?: string };
/** A path or another piece of data as one name inside an element id. */
export const part = (data: string) => encodeURIComponent(data);
export const asksSignIn = (rules: PathRule[]) => rules.some((r) => r.mode === "sign_in");
/** What is sent: the rules without what only the form needs. */
export const sent = (rules: Rule[]): PathRule[] => rules.map(({ path, mode }) => ({ path, mode }));
export const keyed = (rules: PathRule[]): Rule[] => rules.map((r) => ({ ...r, key: r.path }));
/** The paths the adapter wants closed, blocked, before the rules a person added. */
export const withClosed = (rules: Rule[], closed: ClosedPath[]): Rule[] =>
  [...keyed(closed.filter((c) => !rules.some((r) => r.path === c.path)).map((c) => ({ path: c.path, mode: "blocked" as const }))), ...rules];

let added = 0;

/** One line per path: blocked, only after sign-in, or open. `askable`: a path can ask for
 * sign-in on its own (OpsTend runs the entry, and the name does not ask as a whole). */
export function PathsChoice({ id, rules, onRules, groups, onGroups, closed, askable, field }: {
  id: string; rules: Rule[]; onRules: (v: Rule[]) => void; groups: string[]; onGroups: (v: string[]) => void;
  closed: ClosedPath[]; askable: boolean; field: string;
}) {
  const t = useT();
  const { data } = useData<SignInGroups>("/api/publications/sign-in-groups", []);
  const [typed, setTyped] = useState(groups.join(", "));
  const canAsk = askable && !!data?.provider;
  const change = (key: string, rule: Partial<PathRule>) => onRules(rules.map((r) => ((r.key ?? r.path) === key ? { ...r, ...rule } : r)));
  return (
    <fieldset className="stack public-set">
      <legend className="lbl">{t("Paths with a rule of their own")}</legend>
      <span className="help">{t("A blocked path is not reachable under this name, nor is anything below it. In the local network the application stays as it is.")}</span>
      {rules.map((r, i) => {
        const key = r.key ?? r.path;
        const known = closed.find((c) => c.path === r.path);
        return (
          <div key={key} className="row public-path">
            {known ? <span><span className="mono">{r.path}</span> · {known.label}</span>
              : <Field id={`${id}/path/${part(key)}`} name={t("Path")} labelHidden mono field={`${field}-path-${i}`} placeholder="/admin" value={r.path} onChange={(path) => change(key, { path })} required />}
            <Choice id={`${id}/mode/${part(key)}`} name={t("What happens at {path}", { path: r.path })} labelHidden field={`${field}-mode-${i}`} value={r.mode} onChange={(mode) => change(key, { mode: mode as PathMode })}
              options={[{ value: "blocked", name: t("Blocked") }, ...(canAsk || r.mode === "sign_in" ? [{ value: "sign_in", name: t("Only after sign-in") }] : []), { value: "open", name: t("Open") }]} />
            {!known && <Button id={`${id}/remove/${part(key)}`} name={t("Remove")} small effect="draft" onPress={() => onRules(rules.filter((x) => (x.key ?? x.path) !== key))} />}
          </div>
        );
      })}
      {asksSignIn(rules) && (
        <Field id={`${id}/groups`} name={t("Only these groups (optional)")} mono field={`${field}-groups`} placeholder="family, ops" value={typed}
          onChange={(v) => { setTyped(v); onGroups(words(v).map((g) => g.toLowerCase())); }} />
      )}
      <div><Button id={`${id}/add`} name={t("Add a path")} small effect="draft" onPress={() => onRules([...rules, { path: "", mode: "blocked", key: `new-${++added}` }])} /></div>
    </fieldset>
  );
}

/** Sign in first or not, and which groups may pass. Without a sign-in service, says what to install. */
export function SignInChoice({ id, value, onChange, field, known }: { id: string; value: SignInState; onChange: (v: SignInState) => void; field: string; known?: SignInGroups }) {
  const t = useT();
  // What the form around it has read already is not read again: it would show late here.
  const { data: read } = useData<SignInGroups>(known ? null : "/api/publications/sign-in-groups", []);
  const data = known ?? read;
  const [typed, setTyped] = useState(value.groups.join(", "));
  if (!data) return <Loading />;
  if (!data.provider && value.mode === "none") {
    return <p className="help">{t("Nobody is asked to sign in in front of it: no sign-in service runs. Install Users and sign-in under System services to ask people to sign in here; otherwise the application does that itself.")}</p>;
  }
  const groups = (text: string) => words(text).map((g) => g.toLowerCase());
  const type = (text: string) => { setTyped(text); onChange({ mode: "required", groups: groups(text) }); };
  const chosen = groups(typed);
  return (
    <>
      <Choice id={`${id}/mode`} name={t("Sign in first?")} look="list" field={`${field}-mode`} value={value.mode}
        onChange={(mode) => onChange(mode === "required" ? { mode, groups: chosen } : { mode: "none", groups: [] })}
        options={[{ value: "required", name: t("Yes, people sign in at {provider} first", { provider: data.provider || t("the sign-in service") }) },
          { value: "none", name: t("No, the application asks for sign-in itself or needs none") }]} />
      {value.mode === "required" && (
        <>
          {data.listed && data.groups.length > 0 && (
            <div className="row public-groups">
              {data.groups.map((g) => <Switch key={g} id={`${id}/group/${part(g)}`} name={g} on={chosen.includes(g.toLowerCase())}
                onChange={(on) => type((on ? [...chosen, g.toLowerCase()] : chosen.filter((x) => x !== g.toLowerCase())).join(", "))} />)}
            </div>
          )}
          <Field id={`${id}/groups`} name={t("Only these groups (optional)")} mono field={`${field}-groups`} placeholder="family, ops" value={typed} onChange={type}
            help={data.listed ? t("Groups of the sign-in service: {groups}. Empty: everyone who can sign in.", { groups: data.groups.join(", ") || "-" }) : t("Names of groups in the sign-in service, separated by commas. Empty: everyone who can sign in.")} />
        </>
      )}
    </>
  );
}

/** The sign-in of a new web entry: unless chosen, OpsTend asks people to sign in first
 * when the name is open to everyone and a sign-in service runs. */
export function SignInDefault({ id, known, limited, value, onChange, field }: { id: string; known: SignInGroups; limited: boolean; value: SignInState | null; onChange: (v: SignInState) => void; field: string }) {
  const shown = value ?? { mode: known.provider && !limited ? "required" : "none", groups: [] };
  return <SignInChoice id={id} value={shown} onChange={onChange} field={field} known={known} />;
}

export function Preflight({ id, checks, testid }: { id: string; checks: Check[]; testid: string }) {
  const t = useT();
  return (
    <div className="stack small" data-testid={testid}>
      {checks.map((c) => {
        const word = c.ok ? t("passed") : c.blocking ? t("failed") : t("check");
        const todo = !c.ok && c.todo ? c.todo : "";
        return (
          <Text key={c.id} id={`${id}/${part(c.id)}`} name={c.text} value={[c.text, word, todo].filter(Boolean).join(" ")}>
            <div className="row between"><span>{c.text}</span><Pill state={c.ok ? "ok" : c.blocking ? "failed" : "warning"}>{word}</Pill></div>
            {todo && <span className="muted">{todo}</span>}
          </Text>
        );
      })}
    </div>
  );
}
