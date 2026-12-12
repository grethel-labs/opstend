// Before a self-update restarts the service, everyone signed in sees it coming. Then the
// page waits for OpsTend to answer again and loads itself anew, with the new version's
// web app. Sessions survive the restart, so nobody has to sign in again.
import { useEffect, useState } from "react";
import { onLive, type Session } from "../api";
import { useSession, useTn, useT } from "../lib";
import { Icon } from "./Icon";

type Announced = NonNullable<Session["restart"]>;

const POLL_MS = 2000;

export function RestartNotice() {
  const t = useT();
  const tn = useTn();
  const { session } = useSession();
  const [announced, setAnnounced] = useState<Announced | null>(session.restart ?? null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(
    () =>
      onLive((event) => {
        if (event.type === "restart" && typeof event.version === "string" && typeof event.at === "string") {
          setNow(Date.now()); // the clock only ticks while a restart is announced
          setAnnounced({ version: event.version, at: event.at });
        }
      }),
    [],
  );

  const left = announced ? Math.max(0, Math.round((Date.parse(announced.at) - now) / 1000)) : 0;
  const restarting = announced !== null && left === 0;

  useEffect(() => {
    if (!announced) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [announced]);

  // Restarting: ask until the service answers again, then load the page anew.
  useEffect(() => {
    if (!restarting) return;
    let wasDown = false;
    let stopped = false;
    const look = async () => {
      try {
        const res = await fetch("/api/session", { credentials: "same-origin", headers: { accept: "application/json" } });
        if (!res.ok) throw new Error(String(res.status));
        const answer = (await res.json()) as Session;
        if (wasDown || answer.version !== session.version) {
          if (!stopped) window.location.reload();
          return;
        }
      } catch {
        wasDown = true;
      }
      if (!stopped) window.setTimeout(look, POLL_MS);
    };
    const first = window.setTimeout(look, POLL_MS);
    return () => {
      stopped = true;
      window.clearTimeout(first);
    };
  }, [restarting, session.version]);

  if (!announced) return null;
  return (
    <div className="banner info" role="status" data-testid="restart-notice">
      <Icon name="refresh" />
      <span>
        {restarting
          ? t("OpsTend is restarting with version {version}. This page connects again by itself, and you stay signed in.", { version: announced.version })
          : tn(
              "OpsTend updates to {version} in {count} second. You stay signed in.",
              "OpsTend updates to {version} in {count} seconds. You stay signed in.",
              left,
              { version: announced.version, count: left },
            )}
      </span>
    </div>
  );
}
