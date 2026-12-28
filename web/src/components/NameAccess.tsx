import { useState } from "react";
import { api } from "../api";
import { Button, Choice, Field, Section, Switch, type ActionResult } from "../elements";
import { useData, useT, useTn, when, useLang } from "../lib";
import { ConfirmYourself } from "../pages/Users";

type Mine = { name: string | null; blocked: "" | "other" | "several"; asked_away: string | null };
type Waiting = { name: string; uid: string; reason: "other" | "several"; due_at: string | null; email: string; issuer: string };
type List = { waiting: Waiting[]; recovery_code: boolean; delay_hours: number };

/** What someone is told about their own name: that it is closed to this sign-in, or asked for. */
export function NameNotice() {
  const t = useT();
  const lang = useLang();
  const { data, reload } = useData<Mine>("/api/people/mine", []);
  const [error, setError] = useState<string | null>(null);
  if (!data?.name || (!data.blocked && !data.asked_away)) return null;
  async function decline(): Promise<ActionResult> {
    setError(null);
    try {
      await api.post("/api/people/mine/decline", {});
      reload();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <div className="banner warn" role="alert" data-testid="name-notice">
      {error && <p>{error}</p>}
      {data.blocked === "other" && <p>{t("This sign-in is called {name}, but it is not the one the entries and API keys of that name belong to. They stay closed until an administrator hands the name to this sign-in, under Settings, Accounts.", { name: data.name })}</p>}
      {data.blocked === "several" && <p>{t("The entries and API keys of {name} come from more than one sign-in, so OpsTend does not guess whose they are. An administrator can decide under Settings, Accounts.", { name: data.name })}</p>}
      {data.asked_away && (
        <>
          <p>{t("Your entries and API keys go to another sign-in on {day}. If this is not wanted, decline.", { day: when(data.asked_away, lang) })}</p>
          <Button id="name/decline" name={t("Decline")} look="primary" small effect="change" by="person" call="POST /api/people/mine/decline" onPress={decline} />
        </>
      )}
    </div>
  );
}

/** For administrators: sign-ins that carry a name without owning it, and handing it over. */
export function NameReleases() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { data, reload } = useData<List>("/api/people/sign-ins", []);
  const [off, setOff] = useState<string[]>([]);
  const [who, setWho] = useState("");
  const [code, setCode] = useState("");
  const [mine, setMine] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  if (!data || (!data.waiting.length && !note)) return null;
  const chosen = data.waiting.filter((w) => !off.includes(w.uid));
  // One name goes to one sign-in.
  const twice = new Set(chosen.map((w) => w.name)).size !== chosen.length;
  async function hand(): Promise<ActionResult> {
    setNote(null);
    try {
      const r = await api.post<{ released: boolean }>("/api/people/sign-ins/release", {
        accounts: chosen.map((w) => ({ name: w.name, uid: w.uid })), fresh: who === "other",
        recovery_code: code.trim() || null, your_password: mine,
      });
      setCode(""); setMine(""); setWho(""); reload();
      setNote({ ok: true, text: r.released ? t("Handed over.") : t("Asked. It takes effect after the waiting time; the account that has the name can decline until then.") });
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setNote({ ok: false, text: reason });
      return { ok: false, reason };
    }
  }
  return (
    <Section id="users/names" name={t("Sign-ins waiting for a name")} sub={t("These sign-ins carry a name whose entries and API keys belong to another account, or to several. Until you hand the name over, those stay closed to them.")}>
      <div className="stack">
        {note && <div className={note.ok ? "banner" : "banner warn"} role="status">{note.text}</div>}
        {data.waiting.map((w) => (
          <Switch key={w.uid} id={`users/names/${encodeURIComponent(w.uid)}`}
            name={`${[w.name, w.email, w.issuer].filter(Boolean).join(" · ")}: ${w.due_at ? t("asked, takes effect on {day}", { day: when(w.due_at, lang) }) : w.reason === "several" ? t("what it holds comes from several sign-ins") : t("what it holds belongs to another account")}`}
            on={!off.includes(w.uid)} onChange={(on) => setOff((now) => (on ? now.filter((u) => u !== w.uid) : [...now, w.uid]))} />
        ))}
        {data.waiting.length > 0 && (
          <>
            <Choice id="users/names/whose" name={t("Who made what these names hold?")} value={who} onChange={setWho}
              options={[
                { value: "", name: t("Please choose") },
                { value: "same", name: t("The same people: they keep their entries, API keys and approvals") },
                { value: "other", name: t("Somebody else: throw the entries away unread and revoke the API keys") },
              ]} />
            {data.recovery_code && <Field id="users/names/code" name={t("Recovery code of the fleet")} help={tn("With it the handover counts at once. Without it, it takes {hours} hour.", "With it the handover counts at once. Without it, it takes {hours} hours.", data.delay_hours, { hours: data.delay_hours })} type="password" autoComplete="off" value={code} onChange={setCode} />}
            {!data.recovery_code && <p className="small muted">{tn("The handover takes {hours} hour.", "The handover takes {hours} hours.", data.delay_hours, { hours: data.delay_hours })}</p>}
            <ConfirmYourself id="users/names/confirm" value={mine} onChange={setMine} />
            <Button id="users/names/hand-over" name={t("Hand over")} look="primary" effect="change" by="person" call="POST /api/people/sign-ins/release"
              disabled={(!chosen.length && t("Choose at least one sign-in.")) || (twice && t("A name can only go to one sign-in.")) || (!who && t("Say who made what the names hold."))} onPress={hand} />
          </>
        )}
      </div>
    </Section>
  );
}
