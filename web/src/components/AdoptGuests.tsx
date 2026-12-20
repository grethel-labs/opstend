import { useState } from "react";
import { api } from "../api";
import { useCan, useData, useT } from "../lib";
import { Card, Empty } from "./ui";

type Candidate = { guest: string; name: string; kind: string; address: string; ways: string[]; reason: string; fits: boolean };
type HostKey = { key: string; fingerprint: string };

/** Proxmox guests OpsTend did not make: take one in as a managed node without a vote. */
export function AdoptGuests({ onStart }: { onStart: (taskId: string) => void }) {
  const t = useT();
  const isAdmin = useCan("admin");
  const { data } = useData<{ guests: Candidate[] }>("/api/adoptable-guests");
  const [open, setOpen] = useState<Candidate | null>(null);
  const [hostKey, setHostKey] = useState<HostKey | null>(null);
  const [way, setWay] = useState("login");
  const [user, setUser] = useState("root");
  const [secret, setSecret] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (!data || data.guests.length === 0) return null;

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
  async function take() {
    if (!open || !hostKey) return;
    try {
      const body = way === "login" ? { way, host_key: hostKey.key, user, password: secret } : { way, host_key: hostKey.key };
      const task = await api.post<{ id: string }>(`/api/guests/${encodeURIComponent(open.guest)}/adopt`, body);
      setSecret("");
      onStart(task.id);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }

  return (
    <Card title={t("Guests on your Proxmox servers")} sub={t("Take a guest in as a managed node: updates, findings and backups then apply to it. It gets no vote.")}>
      <ul className="list" data-testid="adoptable-guests">
        {data.guests.map((c) => (
          <li key={c.guest} className="item">
            <div><b>{c.name}</b> <span className="small muted">{c.address || "–"} · {c.kind}</span>{c.reason && <div className="small muted">{c.reason}</div>}</div>
            {isAdmin && <button className="btn" disabled={!c.fits} onClick={() => void choose(c)}>{t("Take in")}</button>}
          </li>
        ))}
      </ul>
      {open && (
        <div className="stack" data-testid="adopt-form">
          {hostKey ? <p className="small">{t("SSH host key of {name}: {fingerprint}. Take it in only if this is the guest you mean.", { name: open.name, fingerprint: hostKey.fingerprint })}</p> : <Empty>{t("Reading the host key…")}</Empty>}
          {open.ways.length > 1 && (
            <fieldset className="choices">
              <label className="choice"><input type="radio" name="adopt-way" checked={way === "guest-agent"} onChange={() => setWay("guest-agent")} /><span><b>{t("Through the guest agent")}</b><span className="small muted">{t("No login needed: OpsTend puts a one-off login in and removes it after the join.")}</span></span></label>
              <label className="choice"><input type="radio" name="adopt-way" checked={way === "login"} onChange={() => setWay("login")} /><span><b>{t("With a login I give")}</b></span></label>
            </fieldset>
          )}
          {way === "login" && (
            <>
              <label className="lbl">{t("User")}<input className="field" value={user} onChange={(e) => setUser(e.target.value)} /></label>
              <label className="lbl">{t("Password")}<input className="field" type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="off" /></label>
            </>
          )}
          <div className="row">
            <button className="btn primary" disabled={!hostKey || (way === "login" && !secret)} onClick={() => void take()}>{t("Take in")}</button>
            <button className="btn" onClick={() => setOpen(null)}>{t("Cancel")}</button>
          </div>
        </div>
      )}
      {error && <div className="banner warn">{error}</div>}
    </Card>
  );
}
