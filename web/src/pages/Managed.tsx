import { asset } from "../mode";
import type { Session } from "../api";
import { Link, List, Section, Text } from "../elements";
import { useT } from "../lib";
import { IslandBanner } from "./Island";

/** A machine at another site: nobody signs in here; it points to where decisions are made. */
export function Managed({ session }: { session: Session }) {
  const t = useT();
  return (
    <main style={{ display: "grid", placeItems: "center", minHeight: "100%", padding: 16 }}>
      <div style={{ width: "min(440px, 100%)", display: "grid", gap: 14 }}>
        <div className="row"><img src={asset("brand/opstend.svg")} alt="" width={40} height={40} /><h1>OpsTend</h1></div>
        {session.island && <IslandBanner island={session.island} journal={false} />}
        {session.removed && <div className="banner warn">{t("This machine was removed from its cluster. What you see here no longer changes. Reinstall it to use it again.")}</div>}
        <Section id="managed/where" name={t("This machine is managed from elsewhere.")}>
          <div className="stack">
            <Text id="managed/where/what" name={t("This machine is managed from elsewhere.")} quiet>{t("It receives updates, backups and applications like every other machine. Sign in and make changes here:")}</Text>
            <List id="managed/where/list" name={t("This machine is managed from elsewhere.")} items={session.managed_by ?? []} idOf={(url) => url.replace(/[^a-zA-Z0-9.-]/g, "-")} nameOf={(url) => url}>
              {(url) => <Link id={`managed/open/${url.replace(/[^a-zA-Z0-9.-]/g, "-")}`} name={url} href={url} look="primary" />}
            </List>
            {session.island && <p className="muted small">{t("Nobody signs in on this machine. Its journal: sudo opstend island")}</p>}
            <p className="muted small">{t("This protects your fleet: whoever breaks into a machine at another site cannot decide anything about the others.")}</p>
          </div>
        </Section>
      </div>
    </main>
  );
}
