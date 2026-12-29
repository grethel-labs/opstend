import { useCallback, useEffect, useMemo, useState } from "react";
import { api, onLive } from "../api";
import { Loading } from "../components/Loading";
import { NameNotice } from "../components/NameAccess";
import { Button, Choice, Dialog, Field, Section, type ActionResult } from "../elements";
import { useCan, useLang, useT, useTn, when } from "../lib";
import { AddService } from "./AddService";
import { AskFirst } from "./AskFirst";
import { counts, filterServices, initials, isSet, complete, personOf, type Agreement, type Service, type Subscriptions } from "./model";
import { ServicePanel } from "./ServicePanel";
import { ReadNow, shownState, StatePill, useStateText, VaultCard, type ShownState } from "./VaultCard";
import { useCategoryLabel } from "./labels";
import "./subscriptions.css";

const FIRST = 24; // tiles of services nobody has, before "Show more"

/** /subscriptions (the household and, for administrators, every person) and /subscriptions/mine. */
export function SubscriptionsPage({ mine }: { mine: boolean }) {
  const t = useT();
  const tn = useTn();
  const isAdmin = useCan("admin");
  const canSeeJobs = useCan("operator");
  const category = useCategoryLabel();
  const path = mine ? "/api/subscriptions/mine" : "/api/subscriptions";
  const [data, setData] = useState<Subscriptions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState({ category: "all", q: "", setOnly: false });
  const [more, setMore] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  // What an administrator's card read; the list itself says only connected and the last good read.
  const [vaultState, setVaultState] = useState<ShownState | null>(null);
  const stateText = useStateText();
  const load = useCallback(() => api.get<Subscriptions>(path).then((d) => { setData(d); setError(null); }, (e: Error) => setError(e.message)), [path]);
  useEffect(() => {
    void load();
    return onLive((e) => { if (e.type === "job") void load(); });
  }, [load]);
  const shown = useMemo(() => (data ? filterServices(data.services, filter) : []), [data, filter]);
  if (error && !data) return <><Head mine={mine} /><div className="banner warn" role="alert">{error}</div></>;
  if (!data) return <Loading />;

  const n = counts(data.services, filter.q, data.categories);
  const browsing = !filter.q && filter.category === "all" && !filter.setOnly;
  const unset = shown.filter((s) => !isSet(s));
  const visible = browsing && !more ? [...shown.filter(isSet), ...unset.slice(0, FIRST)] : shown;
  const hidden = shown.length - visible.length;
  const noPerson = mine && !data.person;
  const vault = data.vault;
  const skipped = vault.connected ? "" : ` · ${t("skipped: Vaultwarden is not connected")}`;
  const who = (h: string) => (h === "household" ? t("Household") : mine ? t("You") : personOf(h) ?? h);
  const service = data.services.find((s) => s.id === open) ?? null;
  const uses = data.services.flatMap((s) => s.used_by);

  return (
    <>
      <Head mine={mine} action={
        <div className="row">
          <VaultPill connected={vault.connected} lastSync={vault.last_sync} state={vault.state ? shownState(vault.connected, vault.state) : vaultState} label={(s) => stateText(s)[0]} />
          {!mine && isAdmin && <Button id="subscriptions/add-open" name={t("Add a service")} effect="look" onPress={() => setAdding(true)} />}
        </div>
      } />
      {error && <div className="banner warn" role="alert">{error}</div>}
      {mine && <NameNotice />}
      {noPerson && !data.blocked && <div className="banner" data-testid="sub-no-person">{t("Subscriptions of your own are for people from the Directory. Sign in with your Directory account to keep them here.")}</div>}
      {mine && !!data.agreements?.length && <Agreements list={data.agreements} reload={load} />}
      <Section id="subscriptions/order" name={t("Where an entry is looked for")}>
        <div className="stack">
          <ol className="sub-steps" data-testid="sub-steps">
            <li className={vault.connected ? "" : "off"}><span className="num">1</span><div><b>{mine ? t("Your entry in Vaultwarden") : t("The person's entry in Vaultwarden")}</b><span className="small muted">{t("The collection of the person the application runs for")}{skipped}</span></div></li>
            <li className={vault.connected ? "" : "off"}><span className="num">2</span><div><b>{t("The household's entry in Vaultwarden")}</b><span className="small muted">{t("The collection \"Household\"")}{skipped}</span></div></li>
            <li><span className="num">3</span><div><b>OpenBao</b><span className="small muted">{t("What is set on this page: the person's entry first, then the household's. Works without Vaultwarden.")}</span></div></li>
          </ol>
          <span className="small muted">{t("The first place that has every field wins. OpsTend reads only these collections, never a person's vault.")}</span>
          {!mine && !isAdmin && canSeeJobs && vault.connected && <ReadNow base="subscriptions/order" uses={uses} onRead={load} />}
        </div>
      </Section>
      {!mine && isAdmin && <VaultCard uses={uses} reload={load} onState={setVaultState} />}
      <div className="sub-filter">
        <Field id="subscriptions/search" name={t("Search services")} labelHidden type="search" placeholder={t("Search services")} value={filter.q}
          onChange={(q) => setFilter((now) => ({ ...now, q }))} />
        <Choice id="subscriptions/categories" name={t("Categories")} labelHidden look="chips" effect="look"
          value={filter.setOnly ? "/set" : filter.category}
          onChange={(v) => setFilter((now) => ({ ...now, category: v === "/set" ? "all" : v, setOnly: v === "/set" }))}
          options={[
            { value: "all", name: `${t("All")} · ${n.all}` }, { value: "/set", name: `${t("With an entry")} · ${n.set}` },
            ...data.categories.filter((c) => n.by[c] > 0 || filter.category === c).map((c) => ({ value: c, name: `${category(c)} · ${n.by[c]}` })),
          ]} />
      </div>
      {visible.length === 0 ? <div className="empty">{t("No service matches. Missing one? Add a service.")}</div> : (
        <div className="sub-tiles">
          {visible.map((s) => <Tile key={s.id} s={s} who={who} onOpen={() => setOpen(s.id)} />)}
        </div>
      )}
      {hidden > 0 && <div><Button id="subscriptions/more" name={tn("Show {count} more service", "Show {count} more services", hidden)} effect="look" onPress={() => setMore(true)} /></div>}
      <Dialog id="subscriptions/service" name={service ? service.name : ""} open={service !== null} onClose={() => setOpen(null)}
        footer={<Button id="subscriptions/service/close" name={t("Close")} effect="look" onPress={() => setOpen(null)} />}>
        {service && <ServicePanel key={service.id} service={service} mine={mine} person={data.person ?? null} isAdmin={isAdmin} canSeeJobs={canSeeJobs} who={who} reload={load} />}
      </Dialog>
      {!mine && isAdmin && <AskFirst />}
      {adding && <AddService categories={data.categories} onClose={() => setAdding(false)} onAdded={async (id) => { await load(); setAdding(false); setOpen(id); }} />}
    </>
  );
}

/** Applications somebody else wants your entry for, those you said yes to and those you took it back from. */
function Agreements({ list, reload }: { list: Agreement[]; reload: () => Promise<void> }) {
  const t = useT();
  const [error, setError] = useState<string | null>(null);
  const [taking, setTaking] = useState<string | null>(null);
  async function takeBack(a: Agreement, remove: boolean): Promise<ActionResult> {
    try {
      const done = await api.post<{ job_failed?: boolean }>(`/api/subscriptions/agreements/${encodeURIComponent(a.id)}/withdraw`, { remove });
      setTaking(null);
      setError(done.job_failed ? t("Your yes is taken back. The job that removes the value could not be created. Try “Remove the value” again later, or ask an administrator to empty it in the settings of {name}.", { name: a.name }) : null);
      await reload();
      return { ok: true };
    } catch (e) {
      setError((e as Error).message);
      return { ok: false, reason: (e as Error).message };
    }
  }
  async function removeValue(a: Agreement): Promise<ActionResult> {
    try {
      await api.post(`/api/subscriptions/agreements/${encodeURIComponent(a.id)}/remove-value`);
      setError(null);
      await reload();
      return { ok: true };
    } catch (e) {
      setError((e as Error).message);
      return { ok: false, reason: (e as Error).message };
    }
  }
  async function answer(a: Agreement, agree: boolean): Promise<ActionResult> {
    try {
      await api.post(`/api/subscriptions/agreements/${encodeURIComponent(a.id)}`, { agree });
      setError(null);
      await reload();
      return { ok: true };
    } catch (e) {
      setError((e as Error).message);
      return { ok: false, reason: (e as Error).message };
    }
  }
  return (
    <Section id="subscriptions/agreements" name={t("Applications and your entries")}>
      <div className="stack">
        {error && <div className="banner warn" role="alert">{error}</div>}
        {list.map((a) => (
          <div key={a.id} className="stack" data-testid={`sub-agreement-${a.state}`}>
            <b>{a.state === "asked"
              ? t("May {name} use your {service} entry?", { name: a.name, service: a.service_name })
              : a.state === "agreed"
                ? t("You agreed that {name} uses your {service} entry.", { name: a.name, service: a.service_name })
                : t("You took back your yes: {name} and your {service} entry.", { name: a.name, service: a.service_name })}</b>
            {a.state === "declined" && <>
              <span className="small muted">{t("Taken back on {day}. {name} keeps the old value.", { day: (a.answered_at ?? "").slice(0, 10), name: a.name })}</span>
              <div className="row">
                <Button id={`subscriptions/agreements/${a.id}/again`} name={t("Agree again")} small effect="change" by="person" call="POST /api/subscriptions/agreements/{}" onPress={() => answer(a, true)} />
                {a.removable && <Button id={`subscriptions/agreements/${a.id}/remove-value`} name={t("Remove the value")} small effect="change" by="person" call="POST /api/subscriptions/agreements/{}/remove-value" onPress={() => removeValue(a)} />}
              </div>
            </>}
            {a.can_take_back && taking !== a.id && (
              <div className="row"><Button id={`subscriptions/agreements/${a.id}/back`} name={t("Take back")} small effect="change" by="person" onPress={async () => { setTaking(a.id); return { ok: true, waits: "confirmation" }; }} /></div>
            )}
            {a.can_take_back && taking === a.id && <>
              <span className="small">{t("{name} keeps the value it has and keeps running. New values of your entry no longer reach it: once you change the password at {service}, it cannot sign in there until someone types a value or you agree again. Changing this setting of it needs your agreement anew.", { name: a.name, service: a.service_name })}</span>
              <span className="small muted">{t("The value cannot be made unknown again. To be safe, change it at its provider.")}</span>
              <div className="row">
                <Button id={`subscriptions/agreements/${a.id}/back-yes`} name={t("Take back")} look="danger" effect="change" by="person" call="POST /api/subscriptions/agreements/{}/withdraw" onPress={() => takeBack(a, false)} />
                {a.removable && <Button id={`subscriptions/agreements/${a.id}/back-remove`} name={t("Take back and remove the value")} effect="change" by="person" call="POST /api/subscriptions/agreements/{}/withdraw" onPress={() => takeBack(a, true)} />}
                <Button id={`subscriptions/agreements/${a.id}/back-no`} name={t("Cancel")} effect="look" onPress={() => setTaking(null)} />
              </div>
              {a.removable && <span className="small muted">{t("Removing the value is a job that waits for approval; what the application does with the entry then stops.")}</span>}
            </>}
            {a.state === "asked" && <>
              <span className="small muted">{t("{by} asked. The application gets the values of the entry, in its sandbox and in operation, and an administrator of its host can read them there.", { by: a.by_name })}</span>
              <div className="row">
                <Button id={`subscriptions/agreements/${a.id}/yes`} name={t("Agree")} look="primary" effect="change" by="person" call="POST /api/subscriptions/agreements/{}" onPress={() => answer(a, true)} />
                <Button id={`subscriptions/agreements/${a.id}/no`} name={t("Do not agree")} effect="change" by="person" call="POST /api/subscriptions/agreements/{}" onPress={() => answer(a, false)} />
              </div>
            </>}
          </div>
        ))}
      </div>
    </Section>
  );
}

function Head({ mine, action }: { mine: boolean; action?: React.ReactNode }) {
  const t = useT();
  return (
    <div className="page-head">
      <div className="sub-head">
        <h1>{mine ? t("My subscriptions") : t("Subscriptions")}</h1>
        <p className="muted">{mine
          ? t("Your own credentials for streaming and other services. Administrators do not see the values on OpsTend's pages. When an application uses your entry, the value lies with it, and whoever manages it can read it there. Here you see which applications use it.")
          : t("Credentials for streaming and other services, kept once and used by several applications. For the whole household or for one person.")}</p>
      </div>
      {action}
    </div>
  );
}

function Tile({ s, who, onOpen }: { s: Service; who: (h: string) => string; onOpen: () => void }) {
  const t = useT();
  const tn = useTn();
  const category = useCategoryLabel();
  const partial = s.holders.some((h) => !complete(s, h));
  return (
    <Button id={`subscriptions/tiles/${encodeURIComponent(s.id)}`} name={s.name} effect="look" data-testid={`sub-tile-${s.id}`} onPress={onOpen}>
      <span className="sub-ico" aria-hidden="true">{initials(s.name)}</span>
      <span className="sub-text">
        <b>{s.name}</b>
        <span className="small muted">{category(s.category)}{s.own && <> · {t("added here")}</>}</span>
        <span className="small">{s.holders.length ? [...new Set(s.holders.map((h) => who(h.holder)))].join(", ") : <span className="muted">{t("not set")}</span>}
          {partial && <> · <span className="sub-warn">{t("incomplete")}</span></>}</span>
        {s.used_by.length > 0 && <span className="small muted">{tn("used by {count} application", "used by {count} applications", s.used_by.length)}</span>}
      </span>
    </Button>
  );
}

/** The password manager in the page's head. The list says its state (older nodes do not: then what an
 * administrator's card read). Green only once read and when the last read worked. */
function VaultPill({ connected, lastSync, state, label }: {
  connected: boolean; lastSync: string | null; state: ShownState | null; label: (s: ShownState) => string;
}) {
  const t = useT();
  const lang = useLang();
  if (!connected) return <span className="pill plain" data-testid="sub-vault">{t("Vaultwarden not connected")}</span>;
  if (state && state !== "ok" && state !== "setup") { // incomplete included: connected, never green
    return <StatePill state={state} testId="sub-vault">{t("Vaultwarden connected · {state}", { state: label(state) })}</StatePill>;
  }
  if (!lastSync) return <span className="pill plain" data-testid="sub-vault">{t("Vaultwarden connected · not read yet")}</span>;
  return <span className="pill ok" data-testid="sub-vault">{t("Vaultwarden connected · last sync {when}", { when: when(lastSync, lang) })}</span>;
}
