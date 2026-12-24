import { useState } from "react";
import { api, ApiError } from "../api";
import { Button, Field, Link, List, type ActionResult } from "../elements";
import { useLang, useT, when } from "../lib";
import { JobsLine } from "./JobsLine";
import { PLAIN_FIELDS, type Holder, type Service } from "./model";
import { useCategoryLabel, useFieldLabel } from "./labels";

type Props = {
  service: Service; mine: boolean; person: string | null; isAdmin: boolean; canSeeJobs: boolean;
  who: (holder: string) => string; reload: () => Promise<unknown>;
};

/** Who has the service and from where, its fields, which applications use it; setting, showing and
 * removing the entry the person may handle: the household's for an administrator, one's own on My subscriptions. */
export function ServicePanel({ service, mine, person, isAdmin, canSeeJobs, who, reload }: Props) {
  const t = useT();
  const lang = useLang();
  const field = useFieldLabel();
  const category = useCategoryLabel();
  // The one entry this person may change here, and where.
  const own = mine ? (person ? `person:${person}` : null) : isAdmin ? "household" : null;
  const base = `/api/subscriptions/${mine ? "mine" : "household"}/${encodeURIComponent(service.id)}`;
  const [editing, setEditing] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);
  const [shown, setShown] = useState<{ field: string; value: string } | null>(null);
  const [jobs, setJobs] = useState<string[]>([]);
  // Only an entry kept in OpenBao is changed here; one in Vaultwarden is changed there.
  const inOpenbao = (h: Holder) => h.found_in === "openbao-household" || h.found_in === "openbao-person";
  const has = service.holders.find((h) => h.holder === own && inOpenbao(h));

  const failed = (e: unknown) => {
    const reason = e instanceof ApiError && e.status === 503 ? t("Waits for OpenBao: {reason}", { reason: e.message }) : (e as Error).message;
    setError(reason);
    return { ok: false as const, reason };
  };
  async function act(run: () => Promise<{ jobs?: string[] }>, after: () => void): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    setJobs([]);
    try {
      setJobs((await run()).jobs ?? []);
      await reload();
      after();
      return { ok: true };
    } catch (e) {
      return failed(e);
    } finally {
      setBusy(false);
    }
  }
  const save = () => act(() => api.put<{ jobs?: string[] }>(base, { fields: Object.fromEntries(Object.entries(values).filter(([, v]) => v)) }), () => { setEditing(false); setValues({}); });
  const remove = () => act(() => api.del<{ jobs?: string[] }>(base), () => setRemoving(false));
  async function reveal(f: string): Promise<ActionResult> {
    setError(null);
    try {
      setShown(await api.post<{ field: string; value: string }>(`${base}/reveal`, { field: f }));
      return { ok: true };
    } catch (e) {
      return failed(e);
    }
  }
  const id = `subscriptions/service`;
  const found = (h: Holder) => ({
    "vault-person": t("Vaultwarden · {person}", { person: who(h.holder) }), "vault-household": t("Vaultwarden · household"),
    "openbao-person": "OpenBao", "openbao-household": "OpenBao", typed: t("typed in"), nowhere: t("nowhere"), gone: t("source gone"),
  })[h.found_in];

  return (
    <div className="stack sub-panel">
      <p className="small muted">{category(service.category)} · {t("Fields: {fields}", { fields: service.fields.map(field).join(", ") })}{service.domains.length > 0 && <> · {service.domains.join(", ")}</>}</p>
      <h3>{t("Who has an entry")}</h3>
      {service.holders.length === 0 && <p className="muted">{mine ? t("You have no entry for {name} yet.", { name: service.name }) : t("Nobody has an entry for {name} yet.", { name: service.name })}</p>}
      {service.holders.length > 0 && <List id={`${id}/holders`} name={t("Who has an entry")} items={service.holders}
        idOf={(h) => `${encodeURIComponent(h.holder)}/${h.found_in}`} nameOf={(h) => who(h.holder)}>{(h) => {
        const vault = !inOpenbao(h);
        const mayAct = h.holder === own && !vault;
        return (
          <div className="sub-holder" data-testid={`sub-holder-${h.holder}${vault ? "-vault" : ""}`}>
            <div className="row between"><b>{who(h.holder)}</b><span className="small muted">{found(h)} · {when(h.changed_at, lang)}</span></div>
            <ul className="sub-fields">
              {service.fields.map((f) => <li key={f} className={h.filled[f] ? "" : "missing"}>{h.filled[f] ? `${field(f)} ✓` : t("{field} missing", { field: field(f) })}</li>)}
            </ul>
            {shown && mayAct && <div className="row"><code className="secret-value">{shown.value}</code><Button id={`${id}/hide`} name={t("Hide")} look="quiet" small effect="look" onPress={() => setShown(null)} /></div>}
            {mayAct ? (
              <div className="row">
                {!editing && <Button id={`${id}/change`} name={t("Change")} small effect="look" onPress={() => { setEditing(true); setRemoving(false); }} />}
                {service.fields.filter((f) => h.filled[f]).map((f) => (
                  <Button key={f} id={`${id}/show/${f}`} name={t("Show {field}", { field: field(f) })} small effect="change" by="person" call="POST /api/subscriptions/{}/{}/reveal" onPress={() => reveal(f)} />
                ))}
                {!removing && <Button id={`${id}/remove`} name={t("Remove")} look="danger" small effect="look" onPress={() => { setRemoving(true); setEditing(false); }} />}
              </div>
            ) : vault ? <span className="small muted">{t("Kept in Vaultwarden; it is changed there.")}</span>
              : h.holder !== "household" && <span className="small muted">{t("Only {name} sees the values on OpsTend's pages.", { name: who(h.holder) })}</span>}
          </div>
        );
      }}</List>}
      {own && !has && !editing && (
        <div><Button id={`${id}/set`} name={mine ? t("Set for me") : t("Set for the household")} look="primary" effect="look" onPress={() => setEditing(true)} /></div>
      )}
      {editing && (
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <span className="small muted">{has ? t("Only what you type changes; empty fields stay as they are.") : t("Kept in OpenBao; only OpsTend reads there.")}</span>
          {service.fields.map((f) => (
            <Field key={f} id={`${id}/field/${f}`} name={field(f)} field={`sub-${f}`} type={PLAIN_FIELDS.has(f) ? "text" : "password"} autoComplete="off"
              value={values[f] ?? ""} onChange={(v) => setValues((now) => ({ ...now, [f]: v }))} />
          ))}
          <div className="row">
            <Button id={`${id}/save`} name={busy ? t("Saving …") : t("Save in OpenBao")} look="primary" effect="change" by="person" call="PUT /api/subscriptions/{}/{}" submit
              disabled={busy ? t("Saving …") : !Object.values(values).some(Boolean) && t("Give at least one field.")} onPress={save} />
            <Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={() => { setEditing(false); setValues({}); }} />
          </div>
        </form>
      )}
      {removing && (
        <div className="banner warn stack">
          <span>{t("Remove the entry for {name}? Applications that use it keep the value they have.", { name: service.name })}</span>
          <div className="row">
            <Button id={`${id}/remove-for-good`} name={t("Remove for good")} look="danger" effect="change" by="person" call="DELETE /api/subscriptions/{}/{}" busy={busy} onPress={remove} />
            <Button id={`${id}/keep`} name={t("Cancel")} effect="look" onPress={() => setRemoving(false)} />
          </div>
        </div>
      )}
      {error && <div className="banner warn" role="alert">{error}</div>}
      <JobsLine base="subscriptions/service" ids={jobs} canSeeJobs={canSeeJobs} uses={service.used_by} holder={own} />
      <h3>{t("Used by")}</h3>
      <ul className="sub-used" data-testid="sub-used">
        {service.used_by.length === 0 ? <li className="muted">{t("No application uses it yet.")}</li> : service.used_by.map((u) => (
          <li key={`${u.workload}:${u.holder}`}><Link id={`${id}/used/${encodeURIComponent(u.workload)}/${encodeURIComponent(u.holder)}`} name={u.name} to={`/apps/${encodeURIComponent(u.workload)}?tab=config`} /> <span className="muted">· {t("gets the entry of {holder}", { holder: who(u.holder) })}</span></li>
        ))}
      </ul>
    </div>
  );
}
