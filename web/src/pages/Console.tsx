import { useEffect, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { Mascot } from "../components/Zorec";
import { href, isDark, useCan, useLang, useRoute, useT } from "../lib";

type ConsoleAnswer = { text: string; commands: { command: string; why: string }[]; model: string | null; seconds: number | null };

const C = {
  zorec: "\x1b[38;5;141m",
  dim: "\x1b[2m",
  bold: "\x1b[1m",
  green: "\x1b[32m",
  yellow: "\x1b[33m",
  reset: "\x1b[0m",
};

function wrap(text: string) {
  return text.replace(/\r?\n/g, "\r\n");
}

/** Plain text of the last lines on screen, for Zorec's context. */
function screen(term: Terminal, lines = 400) {
  const buf = term.buffer.active;
  const out: string[] = [];
  for (let i = Math.max(0, buf.length - lines); i < buf.length; i++) {
    out.push(buf.getLine(i)?.translateToString(true) ?? "");
  }
  return out.join("\n").replace(/\n+$/, "");
}

export function Console() {
  const t = useT();
  const lang = useLang();
  const route = useRoute();
  const isAdmin = useCan("admin");
  const target = route.params.get("target") ?? "";
  const label = route.params.get("label") ?? target.split(":").slice(-1)[0];
  const host = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<"connecting" | "open" | "closed">("connecting");
  const [mood, setMood] = useState<"idle" | "thinking" | "acting">("idle");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!host.current || !target || !isAdmin) return;
    const dark = isDark();
    const term = new Terminal({
      cursorBlink: true,
      fontFamily: "ui-monospace, 'JetBrains Mono', 'Fira Code', Menlo, monospace",
      fontSize: 14,
      scrollback: 5000,
      theme: dark
        ? { background: "#0e1716", foreground: "#d9e6e4", cursor: "#5fd3c4", selectionBackground: "#2a4a46" }
        : { background: "#fbfcfc", foreground: "#1d2b2a", cursor: "#0b7168", selectionBackground: "#cde7e3" },
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host.current);
    fit.fit();
    setState("connecting");
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/api/console?target=${encodeURIComponent(target)}&cols=${term.cols}&rows=${term.rows}`);
    ws.binaryType = "arraybuffer";
    const enc = new TextEncoder();

    // @zorec mode: a line that starts with "@" goes to Zorec instead of the shell.
    let atLineStart = true;
    let zorec: string | null = null;
    let pending: { command: string; why: string }[] = [];
    const history: { role: string; content: string }[] = [];
    const send = (s: string) => ws.readyState === WebSocket.OPEN && ws.send(enc.encode(s));

    function offerNext() {
      const next = pending[0];
      if (!next) {
        term.write(`${C.dim}${t("Back to the shell.")}${C.reset}\r\n`);
        send("\r");
        return;
      }
      term.write(`\r\n${C.zorec}❯${C.reset} ${C.bold}${next.command}${C.reset}${next.why ? `  ${C.dim}# ${next.why}${C.reset}` : ""}\r\n`);
      term.write(`${C.dim}${t("[Enter] run · [s] skip · [Esc] stop")}${C.reset} `);
    }

    async function askZorec(question: string) {
      setMood("thinking");
      term.write(`\r\n${C.zorec}${t("Zorec is thinking …")}${C.reset}`);
      try {
        const a = await api.post<ConsoleAnswer>("/api/zorec/console", { target, question, output: screen(term), history });
        history.push({ role: "user", content: question }, { role: "assistant", content: a.text });
        term.write(`\r\x1b[2K${C.zorec}● Zorec${C.reset}${a.model ? `${C.dim} · ${a.model}${a.seconds != null ? ` · ${a.seconds} s` : ""}${C.reset}` : ""}\r\n`);
        term.write(wrap(a.text) + "\r\n");
        pending = a.commands;
        if (pending.length) {
          setMood("acting");
          offerNext();
        } else {
          setMood("idle");
          send("\r");
        }
      } catch (e) {
        term.write(`\r\x1b[2K${C.yellow}${(e as Error).message}${C.reset}\r\n`);
        setMood("idle");
        send("\r");
      }
    }

    term.onData((data) => {
      if (pending.length) {
        if (data === "\r") {
          const cmd = pending.shift()!;
          term.write(`${C.green}${t("running")}${C.reset}\r\n`);
          send(cmd.command + "\r");
          if (pending.length) window.setTimeout(offerNext, 700);
          else setMood("idle");
        } else if (data === "s") {
          pending.shift();
          term.write(`${C.dim}${t("skipped")}${C.reset}`);
          offerNext();
        } else if (data === "\x1b" || data === "\x03") {
          pending = [];
          setMood("idle");
          term.write(`${C.dim}${t("stopped")}${C.reset}\r\n`);
          send("\r");
        }
        return;
      }
      if (zorec !== null) {
        if (data === "\r") {
          const q = zorec.replace(/^@(zorec)?\s*/i, "");
          zorec = null;
          if (q) askZorec(q);
          else { term.write("\r\n"); send("\r"); }
        } else if (data === "\x7f") {
          if (zorec.length > 1) { zorec = zorec.slice(0, -1); term.write("\b \b"); }
          else { zorec = null; term.write("\b \b"); }
        } else if (data === "\x03" || data === "\x1b") {
          zorec = null;
          term.write(`^C\r\n`);
          send("\r");
        } else if (!data.startsWith("\x1b")) {
          zorec += data;
          term.write(`${C.zorec}${data}${C.reset}`);
        }
        return;
      }
      if (atLineStart && data === "@") {
        zorec = "@";
        term.write(`${C.zorec}@${C.reset}`);
        return;
      }
      atLineStart = data === "\r" || data === "\x03" || data === "\x15";
      send(data);
    });

    ws.onopen = () => {
      setState("open");
      term.focus();
    };
    ws.onmessage = (ev) => {
      if (typeof ev.data === "string") {
        const msg = JSON.parse(ev.data);
        if (msg.type === "exit") term.write(`\r\n${C.dim}${t("Session ended ({code}).", { code: msg.code })}${C.reset}\r\n`);
        if (msg.type === "error") term.write(`\r\n${C.yellow}${msg.message}${C.reset}\r\n`);
        return;
      }
      const text = new Uint8Array(ev.data);
      term.write(text);
      // A fresh prompt line means the next "@" starts a question for Zorec.
      const tail = new TextDecoder().decode(text.slice(-4));
      if (/[#$%>] ?$/.test(tail)) atLineStart = true;
    };
    ws.onclose = (ev) => {
      setState("closed");
      if (ev.code === 4401) term.write(`\r\n${C.yellow}${t("Only administrators can open consoles.")}${C.reset}\r\n`);
      else if (ev.code === 4404) term.write(`\r\n${C.yellow}${t("This console target does not exist.")}${C.reset}\r\n`);
    };
    const onResize = () => {
      fit.fit();
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
    };
    const observer = new ResizeObserver(onResize);
    observer.observe(host.current);
    return () => {
      observer.disconnect();
      ws.close();
      term.dispose();
    };
  }, [target, isAdmin, reload, lang]);

  if (!isAdmin) return <div className="banner warn">{t("Only administrators can open consoles.")}</div>;

  return (
    <div className="console-page">
      <div className="page-head">
        <div>
          <div className="eyebrow">{target.startsWith("container:") ? t("Container console") : t("Host console")}</div>
          <h1>{label}</h1>
        </div>
        <div className="row">
          <span className={`pill ${state === "open" ? "ok" : state === "connecting" ? "info" : "plain"}`}>
            {{ connecting: t("Connecting …"), open: t("Connected"), closed: t("Closed") }[state]}
          </span>
          {state === "closed" && <button className="btn" onClick={() => setReload((r) => r + 1)}><Icon name="refresh" size={14} />{t("Reconnect")}</button>}
          <a className="btn ghost" href={href("/infra")}>{t("Close")}</a>
        </div>
      </div>
      <div className="console-hint" data-zorec="console-hint">
        <Mascot mood={mood} size={28} />
        <span>{t("Type @zorec and a question to ask Zorec about this machine. It proposes commands; each runs only when you press Enter.")}</span>
      </div>
      <div ref={host} className="console-term" data-zorec="terminal" />
    </div>
  );
}
