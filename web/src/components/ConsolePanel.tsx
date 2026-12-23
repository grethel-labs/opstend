import { ONLINE_DEMO } from "../mode";
import { useEffect, useRef, useState } from "react";
import type RFB from "@novnc/novnc";
import { TerminalView, type ConsoleState, type Mood } from "../pages/Console";
import { ScreenView } from "../pages/Screen";
import { Button, Section, Text, type ActionResult } from "../elements";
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
  // Another target is another panel: it starts closed again and never takes the session along.
  return <LivePanel key={`${kind} ${target}`} target={target} label={label} kind={kind} start={start} />;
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

  // The keyboard of a phone lies over the page: the enlarged panel ends above it.
  useEffect(() => {
    const view = window.visualViewport;
    const node = box.current;
    if (size !== "expanded" || !view || !node) return;
    const fit = () => node.style.setProperty("--keyboard", `${Math.max(0, Math.round(window.innerHeight - view.height - view.offsetTop))}px`);
    fit();
    view.addEventListener("resize", fit);
    view.addEventListener("scroll", fit);
    return () => {
      view.removeEventListener("resize", fit);
      view.removeEventListener("scroll", fit);
      node.style.removeProperty("--keyboard");
    };
  }, [size]);

  if (!isAdmin) return null;
  const title = kind === "terminal" ? t("Console") : t("Screen");
  // Opening starts a session on a machine, which is written down: a person's step.
  const call = kind === "screen" ? "POST /api/guests/{}/screen" : undefined;
  const done = async (run: () => void): Promise<ActionResult> => { run(); return { ok: true }; };

  const icon = <Icon name={kind === "terminal" ? "terminal" : "screen"} size={20} />;
  if (size === "closed") {
    return (
      <section className="console-panel closed" aria-label={title}>
        <Section id="console" name={title} title={<>{icon} {title}</>} data-zorec="console-panel">
          <p className="muted">
            {kind === "terminal"
              ? t("A shell on {name}. Type @zorec and a question to get help with what you see.", { name: label })
              : t("The screen of {name}, with keyboard and mouse.", { name: label })}
          </p>
          <Button id="console/open" name={kind === "terminal" ? t("Open console") : t("Open screen")} look="primary" icon="play" effect="change" by="person" call={call}
            data-zorec="console-open" onPress={() => done(() => setSize("compact"))} />
        </Section>
      </section>
    );
  }

  const full = `${title} · ${label}`;
  return (
    <section ref={box} className={`console-panel ${size}${standalone ? " standalone" : ""}`} aria-label={title}
      data-enter={size === "expanded" && !standalone ? "window" : undefined}>
      <Section id="console" name={full} title={<>{icon} {full}</>} flush data-zorec="console-panel"
        sub={<span className={`pill ${state === "open" ? "ok" : state === "connecting" ? "info" : "plain"}`}>
          {{ connecting: t("Connecting …"), open: t("Connected"), closed: t("Closed") }[state]}
        </span>}
        action={<div className="console-tools">
          {kind === "terminal" && <span title={t("Type @zorec and a question")}><Mascot gesture={{ idle: "neutral", thinking: "thinking", acting: "executing" }[mood] as Gesture} size={24} /></span>}
          {kind === "screen" && state === "open" && <Button id="console/ctrl-alt-del" name="Ctrl+Alt+Del" small effect="change" by="person" onPress={() => done(() => rfb.current?.sendCtrlAltDel())} />}
          {state === "closed" && <Button id="console/reconnect" name={t("Reconnect")} icon="refresh" iconOnly small effect="change" by="person" call={call} onPress={() => done(() => setReload((r) => r + 1))} />}
          {!standalone && (
            <Button id="console/resize" name={`${size === "expanded" ? t("Make smaller") : t("Enlarge")} (Ctrl+Shift+F)`} icon={size === "expanded" ? "shrink" : "expand"} iconOnly small effect="look"
              data-zorec="console-resize" onPress={() => setSize(size === "expanded" ? "compact" : "expanded")} />
          )}
          {!standalone && <Button id="console/close" name={t("Close")} icon="close" iconOnly small effect="look" onPress={() => setSize("closed")} />}
        </div>}>
        {error && <div className="banner warn small">{error}</div>}
        <div className="console-body">
          {/* one element for the whole surface, without a value: what is on it is not told */}
          <Text id="console/surface" name={`${title} · ${label}`} value="">
            {kind === "terminal"
              ? <TerminalView target={target} reload={reload} onState={setState} onMood={setMood} />
              : <ScreenView guest={target} reload={reload} onState={setState} onError={setError} control={(r) => { rfb.current = r; }} />}
          </Text>
        </div>
        {kind === "terminal" && size === "expanded" && (
          <footer className="small muted">{t("Type @zorec and a question to ask Zorec about this machine. It proposes commands; each runs only when you press Enter.")}</footer>
        )}
      </Section>
    </section>
  );
}
