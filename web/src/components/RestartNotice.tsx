// Before a self-update restarts the service, everyone signed in sees it coming, five
// minutes ahead. Jobs a restart would cut off may finish first, up to a latest time; if one
// still runs then, OpsTend does not restart and the notice goes. Otherwise
// the page waits for OpsTend to answer again and loads itself anew, with the new version's
// web app. Sessions survive the restart, so nobody has to sign in again.
import { useEffect, useState } from "react";
import { onLive, type Session } from "../api";
import { useLang, useSession, useTn, useT } from "../lib";
import { Icon } from "./Icon";

type Announced = NonNullable<Session["restart"]>;

const POLL_MS = 2000;

// "4 min 59 s", in the reader's language.
function duration(seconds: number, lang: string) {
  const unit = (value: number, name: "minute" | "second") =>
    new Intl.NumberFormat(lang, { style: "unit", unit: name, unitDisplay: "short" }).format(value);
  const minutes = Math.floor(seconds / 60);
  return minutes > 0 ? `${unit(minutes, "minute")} ${unit(seconds % 60, "second")}` : unit(seconds, "second");
}

export function RestartNotice() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { session } = useSession();
  const [announced, setAnnounced] = useState<Announced | null>(session.restart ?? null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(
    () =>
      onLive((event) => {
        if (event.type === "restart" && event.version === null) setAnnounced(null); // called off
        if (event.type === "restart" && typeof event.version === "string" && typeof event.at === "string") {
          setNow(Date.now()); // the clock only ticks while a restart is announced
          setAnnounced({
            version: event.version,
            at: event.at,
            latest: typeof event.latest === "string" ? event.latest : undefined,
            jobs: typeof event.jobs === "number" ? event.jobs : undefined,
          });
        }
      }),
    [],
  );

  const left = announced ? Math.max(0, Math.round((Date.parse(announced.at) - now) / 1000)) : 0;
  const jobs = announced?.jobs ?? 0;
  const waiting = announced !== null && left === 0 && jobs > 0;
  const restarting = announced !== null && left === 0 && !waiting;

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
        const res = await fetch("/api/session", { credentials: "same-origin", headers: { accept: "application/json" }, cache: "no-store" });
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
  const latest = announced.latest
    ? new Date(announced.latest).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" })
    : "";
  return (
    <div className="banner info" role="status" data-testid="restart-notice">
      <Icon name="refresh" />
      <span>
        {restarting
          ? t("OpsTend is restarting with version {version}. This page connects again by itself, and you stay signed in.", { version: announced.version })
          : waiting
            ? tn(
                "OpsTend updates to {version} once {count} running job has finished. If it still runs at {time}, OpsTend stays on its version. You stay signed in.",
                "OpsTend updates to {version} once {count} running jobs have finished. If they still run at {time}, OpsTend stays on its version. You stay signed in.",
                jobs,
                { version: announced.version, count: jobs, time: latest },
              )
            : t("OpsTend updates to {version} in {time}. Jobs that the restart would interrupt wait until after it. You stay signed in.", {
                version: announced.version,
                time: duration(left, lang),
              })}
      </span>
    </div>
  );
}
