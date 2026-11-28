import { useEffect, useRef } from "react";
import RFB from "@novnc/novnc";
import { api } from "../api";
import { ConsolePanel } from "../components/ConsolePanel";
import { useRoute } from "../lib";
import type { ConsoleState } from "./Console";

/** The graphical screen of a Proxmox VM or container, through the OpsTend relay. */
export function ScreenView({ guest, reload = 0, onState, onError, control }: {
  guest: string; reload?: number; onState?: (s: ConsoleState) => void; onError?: (e: string | null) => void;
  control?: (rfb: RFB | null) => void;
}) {
  const host = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!host.current || !guest) return;
    let cancelled = false;
    let rfb: RFB | null = null;
    onState?.("connecting");
    onError?.(null);
    api.post<{ session: string; password: string }>(`/api/guests/${encodeURIComponent(guest)}/screen`).then(
      (s) => {
        if (cancelled || !host.current) return;
        const proto = location.protocol === "https:" ? "wss" : "ws";
        rfb = new RFB(host.current, `${proto}://${location.host}/api/screen/${s.session}`, {
          credentials: { password: s.password },
          wsProtocols: ["binary"],
        });
        rfb.scaleViewport = true;
        rfb.background = "transparent";
        rfb.addEventListener("connect", () => onState?.("open"));
        rfb.addEventListener("disconnect", () => onState?.("closed"));
        control?.(rfb);
      },
      (e) => {
        onError?.(String((e as Error).message));
        onState?.("closed");
      },
    );
    return () => {
      cancelled = true;
      rfb?.disconnect();
      control?.(null);
    };
  }, [guest, reload]); // eslint-disable-line react-hooks/exhaustive-deps

  return <div ref={host} className="screen" data-zorec="screen" />;
}

export function Screen() {
  const route = useRoute();
  const guest = route.params.get("guest") ?? "";
  return <ConsolePanel target={guest} label={route.params.get("label") ?? guest} kind="screen" start="expanded" />;
}
