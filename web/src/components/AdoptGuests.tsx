import { useState } from "react";
import { api } from "../api";
import { Button, Choice, Field, List, Section, type ActionResult, Waits } from "../elements";
import { useCan, useData, useT } from "../lib";

type Candidate = { guest: string; name: string; kind: string; address: string; ways: string[]; reason: string; fits: boolean };
type HostKey = { key: string; fingerprint: string };

/** Proxmox guests OpsTend did not make: take one in as a managed node without a vote. */
export function AdoptGuests({ onStart }: { onStart: (taskId: string) => void }) {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data, waiting } = useData<{ guests: Candidate[] }>("/api/adoptable-guests");
  const [open, setOpen] = useState<Candidate | null>(null);
  const [hostKey, setHostKey] = useState<HostKey | null>(null);
  const [way, setWay] = useState("login");
  const [user, setUser] = useState("root");
  const [secret, setSecret] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (!data || data.guests.length === 0) return <Waits on={waiting} />;

  async function choose(c: Candidate) {
    setError(null);
    setOpen(c);
    setWay(c.ways.includes("guest-agent") ? "guest-agent" : "login");
    setHostKey(null);
    try {
      setHostKey(await api.post<HostKey>(`/api/guests/${encodeURIComponent(c.guest)}/host-key`, {}));
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  async function take(): Promise<ActionResult> {
    if (!open || !hostKey) return { ok: false, reason: t("Reading the host key…") };
    try {
      const body = way === "login" ? { way, host_key: hostKey.key, user, password: secret } : { way, host_key: hostKey.key };
      const task = await api.post<{ id: string }>(`/api/guests/${encodeURIComponent(open.guest)}/adopt`, body);
      setSecret("");
      onStart(task.id);
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }

  const id = "systems/add/adopt";
  return (
    <Section id={id} name={t("Guests on your Proxmox servers")} sub={t("Take a guest in as a managed node: updates, findings and backups then apply to it. It gets no vote.")}>
      <List id={`${id}/guests`} name={t("Guests on your Proxmox servers")} data-testid="adoptable-guests" items={data.guests} idOf={(c) => c.guest} nameOf={(c) => c.name}>
        {(c) => (
          <>
            <span className="add-who"><b>{c.name}</b><span className="small muted">{c.address || "–"} · {c.kind}</span>{c.reason && <span className="small muted">{c.reason}</span>}</span>
            {isAdmin && <Button id={`${id}/guests/${c.guest}/take`} name={t("Take in")} effect="change" call="POST /api/guests/{}/host-key" asks={t("OpsTend asks {address} for its key.", { address: c.address || c.name })} disabled={!c.fits && (c.reason || t("This guest cannot be taken in."))} onPress={async () => { await choose(c); return { ok: true }; }} />}
          </>
        )}
      </List>
      {open && (
        <form className="stack add-narrow" data-testid="adopt-form" onSubmit={(e) => { e.preventDefault(); void take(); }}>
          {hostKey ? <p className="small">{t("SSH host key of {name}: {fingerprint}. Take it in only if this is the guest you mean.", { name: open.name, fingerprint: hostKey.fingerprint })}</p> : <p className="muted" role="status">{t("Reading the host key…")}</p>}
          {open.ways.length > 1 && (
            <Choice id={`${id}/way`} name={t("Sign-in method")} look="list" field="adopt-way" value={way} onChange={setWay}
              options={[
                { value: "guest-agent", name: t("Through the guest agent"), help: t("No login needed: OpsTend puts a one-off login in and removes it after the join.") },
                { value: "login", name: t("With a login I give") },
              ]} />
          )}
          {way === "login" && (
            <>
              <Field id={`${id}/user`} name={t("User")} value={user} onChange={setUser} />
              <Field id={`${id}/password`} name={t("Password")} type="password" value={secret} onChange={setSecret} autoComplete="off" />
            </>
          )}
          <div className="row">
            <Button id={`${id}/start`} name={t("Take in")} look="primary" effect="change" call="POST /api/guests/{}/adopt" submit
              disabled={(!hostKey && t("Reading the host key…")) || (way === "login" && !secret && t("Enter the password first."))} onPress={take} />
            <Button id={`${id}/cancel`} name={t("Cancel")} effect="look" onPress={() => setOpen(null)} />
          </div>
        </form>
      )}
      {error && <div className="banner warn" role="alert">{error}</div>}
    </Section>
  );
}
