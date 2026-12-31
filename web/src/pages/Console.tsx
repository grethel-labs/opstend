import { useEffect, useRef } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { api } from "../api";
import { useLang, useRoute, useT } from "../lib";
import { ConsolePanel } from "../components/ConsolePanel";

type Proposed = { command: string; why: string; kind?: "read_only" | "change" | "blocked"; decision?: "run" | "confirm" | "blocked" };
type ConsoleAnswer = { text: string; commands: Proposed[]; model: string | null; seconds: number | null; notice?: string };

const C = {
  zorec: "\x1b[38;5;141m",
  dim: "\x1b[2m",
  bold: "\x1b[1m",
  green: "\x1b[32m",
  yellow: "\x1b[33m",
  reset: "\x1b[0m",
};

/** Markdown from the model as terminal text: **bold**, `code`, bullets, line endings. */
function wrap(text: string) {
  return text
    .replace(/\*\*([^*\n]+)\*\*/g, "\x1b[1m$1\x1b[22m")
    .replace(/`([^`\n]+)`/g, "\x1b[38;5;37m$1\x1b[39m")
    .replace(/^\s*[*-]\s+/gm, "  • ")
    .replace(/^#+\s*/gm, "")
    .replace(/\r?\n/g, "\r\n");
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

export type ConsoleState = "connecting" | "open" | "closed";
export type Mood = "idle" | "thinking" | "acting";

/** One live terminal. The element only resizes when its container changes; the session stays. */
export function TerminalView({ target, reload = 0, onState, onMood }: {
  target: string; reload?: number; onState?: (s: ConsoleState) => void; onMood?: (m: Mood) => void;
}) {
  const t = useT();
  const lang = useLang();
  const host = useRef<HTMLDivElement>(null);
  const setState = (s: ConsoleState) => onState?.(s);
  const setMood = (m: Mood) => onMood?.(m);

  useEffect(() => {
    if (!host.current || !target) return;
    // paper and ink of the look, light or dark: the terminal wants the values, not the names
    const token = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(`--look-${name}`).trim();
    const term = new Terminal({
      cursorBlink: true,
      fontFamily: "ui-monospace, 'JetBrains Mono', 'Fira Code', Menlo, monospace",
      fontSize: 14,
      scrollback: 5000,
      theme: { background: token("card"), foreground: token("fg"), cursor: token("accent"), selectionBackground: token("soft") },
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
    let pending: Proposed[] = [];
    const history: { role: string; content: string }[] = [];
    const send = (s: string) => ws.readyState === WebSocket.OPEN && ws.send(enc.encode(s));

    function offerNext() {
      const next = pending[0];
      if (!next) {
        term.write(`${C.dim}${t("Back to the shell.")}${C.reset}\r\n`);
        send("\r");
        setMood("idle");
        return;
      }
      if (next.decision === "run") {
        // Allowed by the settings: Zorec types it into the shell on its own.
        pending.shift();
        term.write(`\r\n${C.zorec}❯${C.reset} ${C.bold}${next.command}${C.reset}  ${C.dim}${t("runs automatically")}${C.reset}\r\n`);
        send(next.command + "\r");
        window.setTimeout(offerNext, 900);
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
        if (a.notice) term.write(`${C.yellow}${wrap(a.notice)}${C.reset}\r\n`);
        for (const c of a.commands.filter((c) => c.decision === "blocked")) {
          term.write(`${C.yellow}✗ ${c.command}  ${t("blocked: could destroy data or weaken security")}${C.reset}\r\n`);
        }
        pending = a.commands.filter((c) => c.decision !== "blocked");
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
        // 113: `proxmox.lxc_console.NO_SHELL`, an image without a shell.
        if (msg.type === "exit" && msg.code === 113) term.write(`\r\n${C.yellow}${t("The image of this application has no shell, so there is no console in it.")}${C.reset}\r\n`);
        else if (msg.type === "exit") term.write(`\r\n${C.dim}${t("Session ended ({code}).", { code: msg.code })}${C.reset}\r\n`);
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
  }, [target, reload, lang]); // eslint-disable-line react-hooks/exhaustive-deps

  return <div ref={host} className="console-term" />;
}

/** Full page console (direct links); detail pages embed a ConsolePanel instead. */
export function Console() {
  const route = useRoute();
  const target = route.params.get("target") ?? "";
  const label = route.params.get("label") ?? target.split(":").slice(-1)[0];
  return <ConsolePanel target={target} label={label} kind="terminal" start="expanded" />;
}


