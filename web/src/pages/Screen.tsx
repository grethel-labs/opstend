import { useEffect, useRef, useState } from "react";
import RFB from "@novnc/novnc";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { href, useCan, useRoute, useT } from "../lib";

/** The graphical screen of a Proxmox VM or container, through the OpsTend relay. */
export function Screen() {
  const t = useT();
  const route = useRoute();
  const isAdmin = useCan("admin");
  const guest = route.params.get("guest") ?? "";
  const label = route.params.get("label") ?? guest;
  const host = useRef<HTMLDivElement>(null);
  const rfb = useRef<RFB | null>(null);
  const [state, setState] = useState<"connecting" | "open" | "closed">("connecting");
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!host.current || !guest || !isAdmin) return;
    let cancelled = false;
    setState("connecting");
    setError(null);
    api.post<{ session: string; password: string }>(`/api/guests/${encodeURIComponent(guest)}/screen`).then(
      (s) => {
        if (cancelled || !host.current) return;
        const proto = location.protocol === "https:" ? "wss" : "ws";
        const r = new RFB(host.current, `${proto}://${location.host}/api/screen/${s.session}`, {
          credentials: { password: s.password },
          wsProtocols: ["binary"],
        });
        r.scaleViewport = true;
        r.background = "transparent";
        r.addEventListener("connect", () => setState("open"));
        r.addEventListener("disconnect", () => setState("closed"));
        rfb.current = r;
      },
      (e) => {
        setError(String((e as Error).message));
        setState("closed");
      },
    );
    return () => {
      cancelled = true;
      rfb.current?.disconnect();
      rfb.current = null;
    };
  }, [guest, isAdmin, reload]);

  if (!isAdmin) return <div className="banner warn">{t("Only administrators can open screens.")}</div>;

  return (
    <div className="console-page">
      <div className="page-head">
        <div>
          <div className="eyebrow">{t("Screen")}</div>
          <h1>{label}</h1>
        </div>
        <div className="row">
          <span className={`pill ${state === "open" ? "ok" : state === "connecting" ? "info" : "plain"}`}>
            {{ connecting: t("Connecting …"), open: t("Connected"), closed: t("Closed") }[state]}
          </span>
          {state === "open" && <button className="btn" onClick={() => rfb.current?.sendCtrlAltDel()}>Ctrl+Alt+Del</button>}
          {state === "closed" && <button className="btn" onClick={() => setReload((r) => r + 1)}><Icon name="refresh" size={14} />{t("Reconnect")}</button>}
          <a className="btn ghost" href={href(`/guests/${encodeURIComponent(guest)}`)}>{t("Close")}</a>
        </div>
      </div>
      {error && <div className="banner warn">{error}</div>}
      <div ref={host} className="screen" data-zorec="screen" />
    </div>
  );
}
