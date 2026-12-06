import { asset } from "../mode";
import type { Session } from "../api";
import { useT } from "../lib";
import { IslandBanner } from "./Island";

/** A machine at another site: nobody signs in here; it points to where decisions are made. */
export function Managed({ session }: { session: Session }) {
  const t = useT();
  return (
    <main style={{ display: "grid", placeItems: "center", minHeight: "100%", padding: 16 }}>
      <section className="card" style={{ width: "min(440px, 100%)", padding: 24, display: "grid", gap: 14 }}>
        <div className="row"><img src={asset("brand/opstend.svg")} alt="" width={40} /><h1 style={{ fontSize: "1.4rem" }}>OpsTend</h1></div>
        {session.island && <IslandBanner island={session.island} journal={false} />}
        {session.island && <p className="muted small">{t("Nobody signs in on this machine. Its journal: sudo opstend island")}</p>}
        {session.removed && <div className="banner warn">{t("This machine was removed from its cluster. What you see here no longer changes. Reinstall it to use it again.")}</div>}
        <p><b>{t("This machine is managed from elsewhere.")}</b></p>
        <p className="muted">{t("It receives updates, backups and applications like every other machine. Sign in and make changes here:")}</p>
        <ul>{(session.managed_by ?? []).map((url) => <li key={url}><a href={url} rel="noreferrer">{url}</a></li>)}</ul>
        <p className="muted small">{t("This protects your fleet: whoever breaks into a machine at another site cannot decide anything about the others.")}</p>
      </section>
    </main>
  );
}
