// The storage locations: what each is, whether it was reached, how much room it has, and
// what can be done with it.
import { useState, type FormEvent } from "react";
import { api, type Job } from "../../api";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Fact, Facts, Field, List, State as Pill, type ActionResult } from "../../elements";
import { useLang, useT, useTn, when } from "../../lib";
import { ConfirmYourself } from "../Users";
import { freeShare, KINDS, LOW_SPACE, Note, sayings, size, useConfirmation, needs, type Checked, type Location, type State } from "./common";

export function Locations({ data, reload, onEdit }: { data: State; reload: () => void; onEdit: (l: Location) => void }) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const [busy, setBusy] = useState<string | null>(null);
  const [said, setSaid] = useState<Record<string, string>>({});
  const [removing, setRemoving] = useState<string | null>(null);
  const [signing, setSigning] = useState<string | null>(null);
  const flow = useJobFlow();
  const targetOf = (id: string) => data.rules.backup_targets.findIndex((x) => x.location === id);
  // In the order every backup is copied in; those that are no target follow.
  const rank = (l: Location) => (targetOf(l.id) < 0 ? data.locations.length : targetOf(l.id));
  const ordered = [...data.locations].sort((a, b) => rank(a) - rank(b));
  async function test(l: Location): Promise<ActionResult> {
    setBusy(l.id);
    try {
      const c = await api.post<Checked>(`/api/storage/locations/${l.id}/check`);
      const n = c.reachable_from?.length ?? 0;
      setSaid((prev) => ({ ...prev, [l.id]: c.ok ? tn("{count} of your machines reaches it.", "{count} of your machines reach it.", n, { count: n }) : Object.values(c.errors ?? {})[0] ?? t("No machine of yours reaches it.") }));
      reload();
      setBusy(null);
      return { ok: true };
    } catch (e) {
      const reason = sayings(e);
      setSaid((prev) => ({ ...prev, [l.id]: reason }));
      setBusy(null);
      return { ok: false, reason };
    }
  }
  const lastTest = (l: Location) => {
    const c = l.checked;
    if (l.needs_sign_in) return <Pill tone="warn">{t("Needs a new sign-in")}</Pill>;
    if (c.ok === undefined) return <Pill tone="plain">{t("Not tested yet")}</Pill>;
    return (
      <span>
        <Pill tone={c.ok ? "ok" : "bad"}>{c.ok ? t("Reached") : t("Not reached")}</Pill>
        <span className="muted small"> {c.at ? when(c.at, lang) : ""}</span>
        {!c.ok && c.errors && <span className="small"> {Object.values(c.errors)[0]}</span>}
      </span>
    );
  };
  const roomText = (l: Location) => (freeShare(l.checked) === null ? "–" : t("{free} of {size} free", { free: size(l.checked.free_bytes ?? 0), size: size(l.checked.total_bytes ?? 0) }));
  return (
    <>
    <List id="storage/locations/list" name={t("Storage locations")} items={ordered} idOf={(l) => l.id} nameOf={(l) => l.name}>
      {(l) => {
        const id = `storage/locations/list/${l.id}`;
        const low = (freeShare(l.checked) ?? 1) < LOW_SPACE;
        return (
          <div className="storage-location wide-line" data-testid={`location-${l.id}`}>
            <div className="row between">
              <b>{l.name}</b>
              <span className="muted small storage-place">
                {[targetOf(l.id) >= 0 ? t("Backup target {place}", { place: targetOf(l.id) + 1 }) : "", l.append_only ? t("Does not delete") : ""].filter(Boolean).join(" · ")}
              </span>
            </div>
            <Facts>
              <Fact id={`${id}/kind`} name={t("Kind of storage")} value={KINDS.find(([k]) => k === l.kind)?.[1] ?? l.kind} />
              <Fact id={`${id}/where`} name={t("Where")} value={l.where}><span className="mono small">{l.where}</span></Fact>
              <Fact id={`${id}/test`} name={t("Last test")} state={l.checked.ok === false || l.needs_sign_in ? "warning" : undefined}>{lastTest(l)}{said[l.id] && <span className="small storage-said">{said[l.id]}</span>}</Fact>
              <Fact id={`${id}/room`} name={t("Room")} value={roomText(l)} state={low ? "warning" : undefined}><span className={low ? "warn-text" : undefined}>{roomText(l)}</span></Fact>
            </Facts>
            {l.replaced_on && <Note id={`${id}/replaced`}>{t("Replaced on {date}, for reading only: no new copy goes here. What is here can still be brought back.", { date: new Date(l.replaced_on).toLocaleDateString(lang) })}</Note>}
            {l.start_new?.refused && <Note id={`${id}/start-new-refused`} alert>{l.start_new.refused}</Note>}
            <div className="row">
              {l.start_new && !l.start_new.refused && <Button id={`${id}/start-new`} name={t("Start a new folder")} small effect="change" call="POST /api/storage/locations/{}/start-new" onPress={() => flow.start(() => api.post<Job>(`/api/storage/locations/${l.id}/start-new`))} />}
              <Button id={`${id}/check`} name={t("Test now")} small effect="change" call="POST /api/storage/locations/{}/check" asks={t("OpsTend tries to reach {name}.", { name: l.name })} busy={busy === l.id} onPress={() => test(l)}>{busy === l.id ? t("Trying the storage …") : t("Test now")}</Button>
              {!l.replaced_on && <Button id={`${id}/change`} name={t("Change")} small effect="look" onPress={() => onEdit(l)} />}
              {l.kind === "internxt" && <Button id={`${id}/sign-in-again`} name={t("Sign in again")} small effect="look" pressed={signing === l.id} onPress={() => setSigning(signing === l.id ? null : l.id)} />}
              <Button id={`${id}/remove`} name={t("Remove")} small look="quiet" effect="look" pressed={removing === l.id} onPress={() => setRemoving(removing === l.id ? null : l.id)} />
            </div>
            {signing === l.id && <SignIn location={l} onDone={() => { setSigning(null); reload(); }} />}
            {removing === l.id && <Remove location={l} onDone={() => { setRemoving(null); reload(); }} />}
          </div>
        );
      }}
    </List>
    {flow.dialog}
    </>
  );
}

function Remove({ location, onDone }: { location: Location; onDone: () => void }) {
  const t = useT();
  const { mine, setMine, missing } = useConfirmation();
  const [error, setError] = useState<string | null>(null);
  const id = `storage/locations/list/${location.id}/removing`;
  async function remove(): Promise<ActionResult> {
    setError(null);
    try {
      await api.del(`/api/storage/locations/${location.id}`, { your_password: mine });
      onDone();
      return { ok: true };
    } catch (err) {
      const reason = sayings(err);
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <form className="stack small" onSubmit={(e: FormEvent) => { e.preventDefault(); if (!missing) void remove(); }}>
      <span>{t("What is stored in {name} stays there. OpsTend only forgets how to reach it.", { name: location.name })}</span>
      {location.only_there.length > 0 && <span>{t("Only here, of the copies outside the fleet: {names}.", { names: location.only_there.join(", ") })}</span>}
      {location.only_there_years.length > 0 && <span>{t("Finished years of the log are kept only here: {years}.", { years: location.only_there_years.join(", ") })}</span>}
      {location.inside.length > 0 && <span className="warn-text">{t("The new folder {name} lies inside the old one. Do not delete the whole old folder at the provider, or the new copies are gone too.", { name: location.inside.join(", ") })}</span>}
      {error && <Note id={`${id}/error`} alert>{error}</Note>}
      <ConfirmYourself id={`storage/locations/remove/${location.id}/confirm`} name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
      <div><Button id={`${id}/confirm`} name={t("Remove {name}", { name: location.name })} small look="danger" effect="change" by="person" call="DELETE /api/storage/locations/{}" submit disabled={missing} onPress={remove} /></div>
    </form>
  );
}

/** Sign in to Internxt again, after a password change or when it asked for a code. */
function SignIn({ location, onDone }: { location: Location; onDone: () => void }) {
  const t = useT();
  const { mine, setMine, missing } = useConfirmation();
  const [login, setLogin] = useState("");
  const [code, setCode] = useState("");
  const [asked, setAsked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const id = `storage/locations/list/${location.id}/signing`;
  const off = missing || (!login && t("Enter the Internxt password first."));
  async function go(): Promise<ActionResult> {
    setBusy(true);
    setError(null);
    try {
      await api.post(`/api/storage/locations/${location.id}/sign-in`, { your_password: mine, login, code });
      onDone();
      return { ok: true };
    } catch (err) {
      if (needs(err) === "code") setAsked(true);
      const reason = sayings(err);
      setError(reason);
      setBusy(false);
      return { ok: false, reason };
    }
  }
  return (
    <form className="stack small" onSubmit={(e: FormEvent) => { e.preventDefault(); if (!off && !busy) void go(); }}>
      {error && <Note id={`${id}/error`} alert>{error}</Note>}
      <Field id={`${id}/login`} name={t("Internxt password")} field="storage-login" type="password" autoComplete="off" value={login} onChange={setLogin} />
      {asked && <Field id={`${id}/code`} name={t("Two-factor code")} field="storage-code" inputMode="numeric" autoComplete="one-time-code" secret value={code} onChange={setCode} />}
      <ConfirmYourself id={`storage/locations/sign-in/${location.id}/confirm`} name="account-password" label={t("Your password")} value={mine} onChange={setMine} />
      <div><Button id={`${id}/go`} name={t("Sign in")} small look="primary" effect="change" by="person" call="POST /api/storage/locations/{}/sign-in" submit busy={busy} disabled={off} onPress={go}>{busy ? t("Trying the storage …") : t("Sign in")}</Button></div>
    </form>
  );
}
