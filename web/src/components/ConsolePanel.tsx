import { ONLINE_DEMO } from "../mode";
import { useEffect, useRef, useState } from "react";
import type RFB from "@novnc/novnc";
import { TerminalView, type ConsoleState, type Mood } from "../pages/Console";
import { ScreenView } from "../pages/Screen";
import { useCan, useT } from "../lib";
import { Icon } from "./Icon";
import type { Gesture } from "./mascot/art";
import { Mascot } from "./mascot/Mascot";

type Size = "closed" | "compact" | "expanded";

/**
 * A console or screen next to the details of a host, container or application.
 * It starts closed (opening a root console is a deliberate, audited step), opens as a
 * quarter of the page and can be enlarged to the whole content area and back. The
 * session keeps running while the size changes.
 */
export function ConsolePanel({ target, label, kind, start = "closed" }: {
  target: string; label: string; kind: "terminal" | "screen"; start?: Size;
}) {
  const t = useT();
  if (ONLINE_DEMO) {
    return <div className="banner info">{t("Consoles and screens need a real host, so the online demo has none.")}</div>;
  }
  return <LivePanel target={target} label={label} kind={kind} start={start} />;
}

function LivePanel({ target, label, kind, start }: {
  target: string; label: string; kind: "terminal" | "screen"; start: Size;
}) {
  const t = useT();
  const isAdmin = useCan("admin");
  const [size, setSize] = useState<Size>(start);
  const [state, setState] = useState<ConsoleState>("connecting");
  const [mood, setMood] = useState<Mood>("idle");
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const rfb = useRef<RFB | null>(null);
  const box = useRef<HTMLElement>(null);
  const standalone = start === "expanded";

  // After opening or resizing, typing goes straight back to the shell or screen.
  useEffect(() => {
    if (size === "closed") return;
    const id = window.setTimeout(() => {
      const input = box.current?.querySelector<HTMLElement>(".xterm-helper-textarea");
      if (input) input.focus();
      else rfb.current?.focus();
    }, 60);
    return () => window.clearTimeout(id);
  }, [size]);

  useEffect(() => {
    if (size !== "expanded" || standalone) return;
    const onKey = (e: KeyboardEvent) => {
      // Ctrl+Shift+F toggles; Escape belongs to the shell, so it only shrinks the screen view.
      if ((e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "f") || (kind === "screen" && e.key === "Escape")) {
        e.preventDefault();
        setSize("compact");
      }
    };
    window.addEventListener("keydown", onKey);
    document.body.classList.add("console-expanded");
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.classList.remove("console-expanded");
    };
  }, [size, kind, standalone]);

  if (!isAdmin) return null;
  const title = kind === "terminal" ? t("Console") : t("Screen");

  if (size === "closed") {
    return (
      <section className="console-panel closed" data-zorec="console-panel" aria-label={title}>
        <div className="console-closed">
          <Icon name={kind === "terminal" ? "terminal" : "screen"} size={28} />
          <div>
            <b>{title}</b>
            <p className="small muted">
              {kind === "terminal"
                ? t("A shell on {name}. Type @zorec and a question to get help with what you see.", { name: label })
                : t("The screen of {name}, with keyboard and mouse.", { name: label })}
            </p>
          </div>
          <button className="btn primary" onClick={() => setSize("compact")} data-zorec="console-open">
            <Icon name="play" size={14} />{kind === "terminal" ? t("Open console") : t("Open screen")}
          </button>
        </div>
      </section>
    );
  }

  return (
    <section ref={box} className={`console-panel ${size}${standalone ? " standalone" : ""}`} data-zorec="console-panel" aria-label={title}>
      <header>
        <Icon name={kind === "terminal" ? "terminal" : "screen"} size={16} />
        <b className="ellipsis">{title} · {label}</b>
        <span className={`pill ${state === "open" ? "ok" : state === "connecting" ? "info" : "plain"}`}>
          {{ connecting: t("Connecting …"), open: t("Connected"), closed: t("Closed") }[state]}
        </span>
        <span className="spacer" />
        {kind === "terminal" && <span title={t("Type @zorec and a question")}><Mascot gesture={{ idle: "neutral", thinking: "thinking", acting: "executing" }[mood] as Gesture} size={24} /></span>}
        {kind === "screen" && state === "open" && <button className="btn small" onClick={() => rfb.current?.sendCtrlAltDel()}>Ctrl+Alt+Del</button>}
        {state === "closed" && <button className="icon-btn" onClick={() => setReload((r) => r + 1)} aria-label={t("Reconnect")} title={t("Reconnect")}><Icon name="refresh" size={16} /></button>}
        {!standalone && (
          <button className="icon-btn" onClick={() => setSize(size === "expanded" ? "compact" : "expanded")}
            aria-label={size === "expanded" ? t("Make smaller") : t("Enlarge")} title={`${size === "expanded" ? t("Make smaller") : t("Enlarge")} (Ctrl+Shift+F)`}
            data-zorec="console-resize">
            <Icon name={size === "expanded" ? "shrink" : "expand"} size={16} />
          </button>
        )}
        {!standalone && <button className="icon-btn" onClick={() => setSize("closed")} aria-label={t("Close")} title={t("Close")}><Icon name="close" size={16} /></button>}
      </header>
      {error && <div className="banner warn small">{error}</div>}
      <div className="console-body">
        {kind === "terminal"
          ? <TerminalView target={target} reload={reload} onState={setState} onMood={setMood} />
          : <ScreenView guest={target} reload={reload} onState={setState} onError={setError} control={(r) => { rfb.current = r; }} />}
      </div>
      {kind === "terminal" && size === "expanded" && (
        <footer className="small muted">{t("Type @zorec and a question to ask Zorec about this machine. It proposes commands; each runs only when you press Enter.")}</footer>
      )}
    </section>
  );
}
