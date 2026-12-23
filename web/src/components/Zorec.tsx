import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, onLive, type Job } from "../api";
import type { ModelAnswer } from "../demo/model/BrowserModel";
import { go, href, useCan, useData, useRoute, useT, useTn } from "../lib";
import { ONLINE_DEMO } from "../mode";
import { Reloader } from "../reload";
import { Diagram } from "./Diagram";
import { GESTURES, type Gesture } from "./mascot/art";
import { Mascot, useGaze } from "./mascot/Mascot";
import { moodFor, RECOVERY_MS, SLEEP_AFTER_MS, type FleetState, type Mood } from "./mascot/status";
import { areas } from "../look/nav";
import { Icon } from "./Icon";
import { Pill } from "./ui";
import { Text } from "./ZorecText";

type Ui = { kind: "navigate" | "highlight" | "fill" | "diagram"; target: string; value: string; label: string };
type Answer = {
  text: string; source: "rules" | "model"; model: string | null; provider: string | null; seconds: number | null;
  links: { label: string; href: string }[];
  actions: { title: string; action: string; params: Record<string, unknown>; tool?: string; preview?: string }[];
  used?: string[];
  ui: Ui[];
  commands?: Cmd[];
  state?: "" | "missing-data" | "limit" | "offline";
};
type Cmd = {
  target: string; command: string; why: string; kind: "read_only" | "change" | "blocked"; decision: "run" | "confirm" | "blocked";
  state?: "waiting" | "running" | "done" | "skipped"; code?: number; output?: string;
};
type Msg = {
  id: string; role: "user" | "assistant"; text: string; answer?: Answer; done?: string[]; jobs?: string[];
  cmds?: Cmd[]; round?: number; note?: boolean; followed?: boolean;
  /** Online demo: the question nothing was recorded for, and the browser model's answer. */
  offline?: string; model?: ModelAnswer;
};

// Only the online demo build has it. The condition is written out so that the build of
// the app drops the import and none of its files (the model engine is 30 MB) ship there.
const BrowserModel = import.meta.env.VITE_ONLINE_DEMO === "1" ? lazy(() => import("../demo/model/BrowserModel")) : null;

function targetLabel(target: string) {
  const [kind, ...rest] = target.split(":");
  if (kind === "container") return `${rest[rest.length - 1]} @ ${rest.slice(0, -1).join(":").replace(/^linux:/, "")}`;
  return rest.join(":").replace(/^linux:/, "");
}

let seq = 0;
const newId = () => `${Date.now().toString(36)}-${(seq++).toString(36)}`;
type Status = {
  mode: "rules" | "model"; reason: string; model?: string | null; enabled: boolean; capabilities: string[];
  execution?: { console: string; chat: string; rounds: number }; kill_switch?: boolean;
};
type Sketch = { label: string; source: string };

const STORE = "opstend.zorec";

function load(): Msg[] {
  try {
    return (JSON.parse(sessionStorage.getItem(STORE) || "[]") as Msg[]).map((m) => ({ ...m, id: m.id ?? newId() }));
  } catch {
    return [];
  }
}

// --- what Zorec can see and touch on the current page -------------------------------

function labelOf(el: Element): string {
  const own = el.getAttribute("aria-label") || el.getAttribute("data-zorec-label");
  if (own) return own;
  if (el instanceof HTMLInputElement || el instanceof HTMLSelectElement || el instanceof HTMLTextAreaElement) {
    const lbl = el.closest("label")?.textContent || (el.id && document.querySelector(`label[for="${el.id}"]`)?.textContent);
    return (lbl || el.getAttribute("placeholder") || el.name || "").trim().slice(0, 60);
  }
  return (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 60);
}

function canFill(el: HTMLElement): boolean {
  return !el.closest("[data-zorec-private], [data-zorec-manual]") && !el.hasAttribute("readonly")
    && !el.hasAttribute("disabled")
    && (!(el instanceof HTMLInputElement) || !["password", "hidden"].includes(el.type));
}

function acceptsFill(el: HTMLElement, value: string): boolean {
  const kind = el.getAttribute("data-zorec-kind");
  if (kind === "boolean") return value === "true" || value === "false";
  if (kind === "number") return value !== "" && Number.isFinite(Number(value));
  if (kind === "select" && el instanceof HTMLSelectElement) return Array.from(el.options).some((option) => option.value === value);
  return true;
}

function pageContext(path: string, params: URLSearchParams) {
  const main = document.getElementById("main");
  const elements = Array.from(main?.querySelectorAll("[data-zorec]") ?? [])
    .slice(0, 40)
    .map((el) => ({ key: el.getAttribute("data-zorec"), label: labelOf(el) }));
  const fields = Array.from(main?.querySelectorAll<HTMLInputElement>("input[name], select[name], textarea[name]") ?? [])
    .filter(canFill)
    .slice(0, 30)
    .map((el) => ({ name: el.name, label: labelOf(el), value: el.type === "checkbox" ? String(el.checked) : String(el.value).slice(0, 60) }));
  return {
    route: `#${path}`,
    params: Object.fromEntries(params),
    title: main?.querySelector("h1")?.textContent ?? "",
    elements,
    fields,
  };
}

function find(key: string): HTMLElement | null {
  const esc = CSS.escape(key);
  return document.querySelector<HTMLElement>(`#main [data-zorec="${esc}"]`)
    ?? document.querySelector<HTMLElement>(`#main [name="${esc}"]`)
    ?? document.getElementById(key);
}

const wait = (ms: number) => new Promise((r) => window.setTimeout(r, ms));

async function until(fn: () => HTMLElement | null, ms = 2500) {
  const end = Date.now() + ms;
  for (;;) {
    const el = fn();
    if (el || Date.now() > end) return el;
    await wait(100);
  }
}

function spotlight(el: HTMLElement, label: string) {
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  const ring = document.createElement("div");
  ring.className = "zorec-spot";
  const tip = document.createElement("div");
  tip.className = "zorec-tip";
  tip.textContent = label;
  if (label) ring.appendChild(tip);
  document.body.appendChild(ring);
  const place = () => {
    const r = el.getBoundingClientRect();
    Object.assign(ring.style, { top: `${r.top - 6}px`, left: `${r.left - 6}px`, width: `${r.width + 12}px`, height: `${r.height + 12}px` });
  };
  place();
  const timer = window.setInterval(place, 50);
  window.setTimeout(() => {
    window.clearInterval(timer);
    ring.classList.add("out");
    window.setTimeout(() => ring.remove(), 400);
  }, 5000);
}

/** Type into a React-controlled field so its state updates like a real input. */
async function typeInto(el: HTMLElement, value: string) {
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.focus();
  if (el instanceof HTMLInputElement && el.type === "checkbox") {
    const want = value === "true";
    if (el.checked !== want) el.click();
  } else if (el instanceof HTMLSelectElement) {
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
    setter?.call(el, value);
    el.dispatchEvent(new Event("change", { bubbles: true }));
  } else if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
    const proto = el instanceof HTMLInputElement ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    const step = Math.max(1, Math.ceil(value.length / 24));
    for (let i = Math.min(step, value.length); i < value.length + step; i += step) {
      setter?.call(el, value.slice(0, i));
      el.dispatchEvent(new Event("input", { bubbles: true }));
      await wait(25);
    }
  }
  el.classList.add("zorec-filled");
  window.setTimeout(() => el.classList.remove("zorec-filled"), 4000);
}

// --- the corner button's mood -------------------------------------------------------

/** The fleet's mood, with the short "healthy again" phase and dozing off after a quiet while. */
function useLauncherMood(fleet: FleetState | null): Mood {
  const now: Mood = fleet ? moodFor(fleet, false) : { mood: "quiet", count: 0 };
  const hadProblems = useRef(false);
  const [recovering, setRecovering] = useState(false);
  const [asleep, setAsleep] = useState(false);
  const troubled = ["warning", "critical", "offline"].includes(now.mood);

  useEffect(() => {
    if (!fleet) return;
    if (troubled) {
      hadProblems.current = true;
      setRecovering(false);
      return;
    }
    if (!hadProblems.current) return;
    hadProblems.current = false;
    setRecovering(true);
    const id = window.setTimeout(() => setRecovering(false), RECOVERY_MS);
    return () => window.clearTimeout(id);
  }, [troubled, fleet !== null]); // eslint-disable-line react-hooks/exhaustive-deps

  const mood = fleet ? moodFor(fleet, recovering) : now;
  useEffect(() => {
    setAsleep(false);
    if (mood.mood !== "quiet") return;
    let id = window.setTimeout(() => setAsleep(true), SLEEP_AFTER_MS);
    const wake = () => {
      window.clearTimeout(id);
      setAsleep(false);
      id = window.setTimeout(() => setAsleep(true), SLEEP_AFTER_MS);
    };
    window.addEventListener("pointermove", wake, { passive: true });
    window.addEventListener("keydown", wake);
    return () => {
      window.clearTimeout(id);
      window.removeEventListener("pointermove", wake);
      window.removeEventListener("keydown", wake);
    };
  }, [mood.mood]);

  return asleep && mood.mood === "quiet" ? { mood: "sleepy", count: 0 } : mood;
}

function useMoodLabel() {
  const t = useT();
  const tn = useTn();
  return ({ mood, count }: Mood) => {
    if (mood === "critical") return tn("{count} problem open", "{count} problems open", count);
    if (mood === "warning") return t("1 problem open");
    if (mood === "offline") return t("Something is offline");
    if (mood === "maintenance") return t("Maintenance running");
    if (mood === "working") return tn("Working on {count} job", "Working on {count} jobs", count);
    if (mood === "approval") return tn("{count} decision open", "{count} decisions open", count);
    if (mood === "recovered") return t("Healthy again");
    return t("All quiet");
  };
}

// --- executions started from the chat --------------------------------------------------

function CommandCard({ c, onRun, onSkip }: { c: Cmd; onRun: () => void; onSkip: () => void }) {
  const t = useT();
  const kindLabel = { read_only: t("read-only"), change: t("changes something"), blocked: t("blocked") }[c.kind];
  return (
    <div className={`cmdcard ${c.kind} ${c.state ?? "waiting"}`} data-testid="zorec-command">
      <div className="row">
        <Icon name="terminal" size={14} />
        <span className="small muted ellipsis">{targetLabel(c.target)}</span>
        <span className={`pill ${c.kind === "read_only" ? "ok" : c.kind === "change" ? "warn" : "bad"}`}>{kindLabel}</span>
        <span className="spacer" />
        {c.state === "running" && <span className="spinner" />}
        {c.state === "done" && <span className={`pill ${c.code === 0 ? "ok" : "bad"}`}>{t("exit {code}", { code: c.code })}</span>}
        {c.state === "skipped" && c.kind !== "blocked" && <span className="pill plain">{t("skipped")}</span>}
      </div>
      <code className="cmd">$ {c.command}</code>
      {c.why && <div className="small muted">{c.why}</div>}
      {c.kind === "blocked" && <div className="small warn-text">{t("Blocked: this could destroy data or weaken security. It does not run.")}</div>}
      {c.state === "waiting" && c.decision === "confirm" && (
        <div className="row">
          <button className="btn small primary" onClick={onRun}><Icon name="play" size={14} />{t("Run")}</button>
          <button className="btn small ghost" onClick={onSkip}>{t("Skip")}</button>
        </div>
      )}
      {c.output !== undefined && c.output !== "" && <pre className="cmdout">{c.output}</pre>}
    </div>
  );
}

const JOB_GESTURES: Record<string, Gesture> = {
  previewed: "awaiting-approval", awaiting_approval: "awaiting-approval", scheduled: "awaiting-approval",
  running: "executing", verifying: "verifying", succeeded: "ready", failed: "failed", rolled_back: "recovered",
};

function JobCard({ id, onState }: { id: string; onState: (gesture: Gesture) => void }) {
  const t = useT();
  const [job, setJob] = useState<Job | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const loader = useRef<Reloader | null>(null);
  useEffect(() => {
    let alive = true;
    const r = new Reloader((latest) => api.get<{ job: Job }>(`/api/jobs/${id}`).then((r) => alive && latest() && setJob(r.job), () => undefined));
    loader.current = r;
    r.now();
    const off = onLive((e) => e.type === "job" && e.id === id && r.change());
    return () => {
      alive = false;
      off();
      r.stop();
    };
  }, [id]);
  const reload = useCallback(() => loader.current?.now(), []);
  useEffect(() => {
    const gesture = job && JOB_GESTURES[job.state];
    if (gesture) onState(gesture);
  }, [job?.state]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!job) return <div className="jobcard"><span className="spinner" /></div>;

  async function decide(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      if (approve) await api.post(`/api/jobs/${id}/approve`, { fingerprint: job!.fingerprint });
      else await api.post(`/api/jobs/${id}/reject`, { reason: "Zorec chat" });
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={`jobcard ${job.state}`} data-testid="zorec-job">
      <div className="row">
        <b style={{ flex: 1 }}>{job.title}</b>
        <Pill state={job.state} />
      </div>
      <ol className="steps compact">
        {job.steps.map((s, i) => (
          <li key={i} className={s.state}>
            <span className="dot">{s.state === "succeeded" ? "✓" : s.state === "running" ? <span className="spinner" /> : s.state === "failed" ? "!" : i + 1}</span>
            <div>{s.title || s.effect}{s.error && <div className="small warn-text">{s.error}</div>}</div>
          </li>
        ))}
      </ol>
      {error && <div className="small warn-text">{error}</div>}
      {job.state === "awaiting_approval" && (
        <div className="row">
          <button className="btn small primary" disabled={busy} onClick={() => decide(true)}><Icon name="play" size={14} />{t("Approve and run")}</button>
          <button className="btn small ghost" disabled={busy} onClick={() => decide(false)}>{t("Reject")}</button>
          <a className="btn small ghost" href={href(`/jobs/${id}`)}>{t("Details")}</a>
        </div>
      )}
    </div>
  );
}

// --- the panel ---------------------------------------------------------------------------

/** What a failed request says about Zorec: unreachable, not allowed, or its own mistake. */
function failureGesture(error: unknown): Gesture {
  if (error instanceof ApiError) return error.status >= 500 ? "embarrassed" : "limit";
  return error instanceof TypeError && /fetch|network|load/i.test(error.message) ? "offline" : "embarrassed";
}

/** `asked`: what was typed into the search above; it waits in the window until it is sent. */
export function Zorec({ fleet, asked = null }: { fleet: FleetState | null; asked?: { text: string } | null }) {
  const t = useT();
  const route = useRoute();
  const corner = useLauncherMood(fleet);
  const moodLabel = useMoodLabel();
  const canEdit = useCan("operator");
  const { data: ai } = useData<Status>("/api/zorec/status", ["zorec.settings"]);
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"read" | "edit">("read");
  const [log, setLog] = useState<Msg[]>(load);
  const [text, setText] = useState("");
  const [gesture, setGesture] = useState<Gesture>("listening");
  const busy = gesture === "thinking";
  const [sketches, setSketches] = useState<Sketch[]>([]);
  const [sketch, setSketch] = useState<number | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  useGaze(open);
  const caps = new Set(ai?.capabilities ?? []);
  const logRef = useRef<Msg[]>(log);
  logRef.current = log;

  useEffect(() => {
    try {
      sessionStorage.setItem(STORE, JSON.stringify(log.slice(-30)));
    } catch {
      /* ignore */
    }
    end.current?.scrollIntoView({ block: "end", behavior: "smooth" });
  }, [log, open]);

  useEffect(() => {
    if (!asked) return;
    setText(asked.text);
    setOpen(true);
    input.current?.focus();
  }, [asked]);

  useEffect(() => {
    document.body.classList.toggle("zorec-open", open);
    if (open) window.setTimeout(() => input.current?.focus(), 50);
  }, [open]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && e.shiftKey) {
        e.preventDefault();
        setOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const note = (id: string, line: string) =>
    setLog((l) => l.map((m) => (m.id === id ? { ...m, done: [...(m.done ?? []), line] } : m)));

  async function perform(index: string, ui: Ui[]) {
    if (!ui.length) return;
    setGesture("executing");
    for (const u of ui) {
      if (u.kind === "navigate") {
        go(u.target.replace(/^#/, ""));
        const area = areas(t, true).find((a) => a.path === u.target.replace(/^#/, "").split("?")[0]);
        note(index, t("Opened {page}", { page: u.label || area?.name || u.target }));
        await wait(500);
      } else if (u.kind === "highlight") {
        const el = await until(() => find(u.target));
        if (el) {
          spotlight(el, u.label);
          note(index, t("Showed {thing}", { thing: u.label || labelOf(el) }));
        }
      } else if (u.kind === "fill") {
        const el = await until(() => find(u.target));
        if (el && canFill(el) && acceptsFill(el, u.value)) {
          await typeInto(el, u.value);
          note(index, t("Filled in {field} – check before you send", { field: labelOf(el) || u.target }));
        }
      } else if (u.kind === "diagram") {
        setSketches((s) => {
          setSketch(s.length);
          return [...s, { label: u.label || t("Diagram"), source: u.value }];
        });
        note(index, t("Drew {name}", { name: u.label || t("a diagram") }));
      }
      await wait(250);
    }
    setGesture("answered");
  }

  const patchCmd = (id: string, i: number, patch: Partial<Cmd>) =>
    setLog((l) => l.map((m) => (m.id === id && m.cmds ? { ...m, cmds: m.cmds.map((c, j) => (j === i ? { ...c, ...patch } : c)) } : m)));

  async function runCmd(id: string, i: number, confirmed: boolean, given?: Cmd) {
    const c = given ?? logRef.current.find((m) => m.id === id)?.cmds?.[i];
    if (!c || c.kind === "blocked") return;
    patchCmd(id, i, { state: "running" });
    setGesture(c.kind === "read_only" ? "scanning" : "executing");
    try {
      const r = await api.post<{ code: number; stdout: string; stderr: string }>("/api/zorec/run", { target: c.target, command: c.command, confirmed });
      patchCmd(id, i, { state: "done", code: r.code, output: (r.stdout + (r.stderr ? `\n${r.stderr}` : "")).trim().slice(-6000) });
      setGesture(r.code === 0 ? "answered" : "failed");
    } catch (e) {
      patchCmd(id, i, { state: "done", code: -1, output: String((e as Error).message) });
      setGesture(failureGesture(e));
    }
  }

  /** When every command of an answer is done or skipped, Zorec reads the results (up to the round limit). */
  async function followUp(id: string) {
    await wait(50); // let the last state change render first
    const m = logRef.current.find((x) => x.id === id);
    if (!m?.cmds || m.followed) return;
    if (m.cmds.some((c) => c.state === "running" || c.state === "waiting")) return;
    const ran = m.cmds.filter((c) => c.state === "done");
    if (!ran.length || ai?.mode !== "model") return;
    const round = (m.round ?? 0) + 1;
    if (round > (ai.execution?.rounds ?? 3)) return;
    setLog((l) => l.map((x) => (x.id === id ? { ...x, followed: true } : x)));
    const report = ran.map((c) => `$ ${c.command}   (${targetLabel(c.target)}, exit ${c.code})\n${(c.output ?? "").slice(-2500)}`).join("\n\n");
    await ask(`${t("Results of the commands:")}\n\n${report}`, { note: true, round });
  }

  async function runAll(id: string, cmds: Cmd[]) {
    for (const [i, c] of cmds.entries()) {
      if (c.decision === "run" && c.state === "waiting") await runCmd(id, i, false, c);
    }
    await followUp(id);
  }

  async function ask(question: string, opts: { note?: boolean; round?: number } = {}) {
    const q = question.trim();
    if (!q) return;
    if (!opts.note) setText("");
    const history = logRef.current.slice(-20).map((m) => ({ role: m.role, content: m.text }));
    setLog((l) => [...l, { id: newId(), role: "user", text: q, note: opts.note }]);
    setGesture("thinking");
    try {
      const answer = await api.post<Answer>("/api/zorec", {
        question: q, mode, history, page: pageContext(route.path, route.params),
      });
      const id = newId();
      const cmds = (answer.commands ?? []).map((c) => ({ ...c, state: c.decision === "blocked" ? "skipped" as const : "waiting" as const }));
      setLog((l) => [...l, { id, role: "assistant", text: answer.text, answer, cmds, round: opts.round ?? 0 }]);
      await wait(0);
      if (answer.ui?.length) await perform(id, answer.ui);
      setGesture(answer.state || (cmds.some((c) => c.decision === "confirm") ? "awaiting-approval" : "answered"));
      if (cmds.length) await runAll(id, cmds);
    } catch (e) {
      const offline = ONLINE_DEMO && e instanceof ApiError && e.body?.online_demo === true && !opts.note ? q : undefined;
      // The connection broke off (OpsTend restarted for an update, or the network went):
      // say so instead of a browser error, and keep the question to send again.
      const interrupted = !(e instanceof ApiError) ? failureGesture(e) === "offline" : [502, 503, 504].includes(e.status);
      if (interrupted && !opts.note) setText(q);
      const text = !interrupted
        ? String((e as Error).message)
        : opts.note
          ? t("The answer was interrupted: OpsTend could not be reached, for example while it restarted for an update. Ask again once OpsTend is back.")
          : t("The answer was interrupted: OpsTend could not be reached, for example while it restarted for an update. Your question is in the box again; send it once OpsTend is back.");
      setLog((l) => [...l, { id: newId(), role: "assistant", text, offline }]);
      setGesture(failureGesture(e));
    }
  }

  async function act(index: string, a: Answer["actions"][number]) {
    if (a.tool) {
      try {
        const job = await api.post<Job>("/api/zorec/prepare", { tool: a.tool, arguments: a.params });
        setLog((l) => l.map((m) => (m.id === index ? { ...m, jobs: [...(m.jobs ?? []), job.id] } : m)));
      } catch (e) {
        note(index, String((e as Error).message));
      }
      return;
    }
    if (a.action === "rollout.plan") return go("/updates");
    if (a.action === "deploy.analyze") return go(`/apps/new?repo=${encodeURIComponent(String(a.params.repo ?? ""))}`);
    const target = String(a.params.guest ?? a.params.device ?? a.params.host ?? a.params.service ?? a.params.workload ?? "fleet");
    try {
      const job = await api.post<Job>("/api/jobs", { title: a.title, target, reason: "Zorec", steps: [{ action: a.action, params: a.params }] });
      setLog((l) => l.map((m) => (m.id === index ? { ...m, jobs: [...(m.jobs ?? []), job.id] } : m)));
    } catch (e) {
      note(index, String((e as Error).message));
    }
  }

  // The rules answer these without a model; tests/test_zorec.py asks each in every language.
  const suggestions: Record<string, string[]> = {
    "/": [t("What is going on?"), t("Which updates are available?"), t("What should I do first?")],
    "/network": [t("Anything odd in the network?"), t("Show me the topology")],
    "/security": [t("How is security?"), t("Explain the most urgent finding")],
    "/updates": [t("Which updates are available?")],
  };
  // These need a language model, so they are offered only with one.
  const modelSuggestions: Record<string, string[]> = {
    "/apps": [t("Which application fits for monitoring?"), t("How are my applications isolated?")],
    "/settings": [t("Which permissions does Zorec need for night-time fixes?")],
  };
  const section = "/" + (route.path.split("/")[1] ?? "");
  const chips = (ai?.mode === "model" ? modelSuggestions[section] : undefined) ?? suggestions[section] ?? suggestions["/"];
  // The gestures follow what happens; only the catalog of faces is ever shown.
  const shown: Gesture = gesture === "listening" && ai && !ai.enabled && log.length === 0 ? "setup" : gesture;
  const modelLabel = ai?.mode === "model" ? (ai.model ?? ai.reason) : t("rule based");

  if (!open) {
    return (
      <button className={`zorec-fab ${corner.mood}`} onClick={() => setOpen(true)} title="Ctrl+Shift+K" data-mood={corner.mood}>
        <Mascot mood={corner.mood} size={44} follow />
        <span>{t("Ask Zorec")}<small>{moodLabel(corner)}</small></span>
      </button>
    );
  }

  return (
    <>
      {sketch !== null && sketches[sketch] && (
        <aside className="zorec-canvas" aria-label={t("Diagram")}>
          <header>
            <Icon name="diagram" />
            <b style={{ flex: 1 }}>{sketches[sketch].label}</b>
            {sketches.length > 1 && (
              <div className="seg">{sketches.map((s, i) => <button key={i} aria-pressed={i === sketch} onClick={() => setSketch(i)} title={s.label}>{i + 1}</button>)}</div>
            )}
            <button className="icon-btn" onClick={() => setSketch(null)} aria-label={t("Close")}><Icon name="close" /></button>
          </header>
          <Diagram source={sketches[sketch].source} ratio={4 / 3} label={sketches[sketch].label} />
        </aside>
      )}
      <aside className={`zorec${mode === "edit" ? " edit" : ""}`} aria-label="Zorec">
        <header>
          <span title={t(GESTURES[shown].title)} data-testid="zorec-gesture" data-gesture={shown}><Mascot gesture={shown} size={40} /></span>
          <div style={{ flex: 1, minWidth: 0 }}>
            <b>Zorec</b>
            <div className="small muted sub" title={ai?.reason}>{busy ? t("thinking …") : gesture === "executing" ? t("working in the app …") : modelLabel}</div>
          </div>
          {canEdit && (caps.has("propose") || caps.has("execute")) && (
            <div className="seg" role="group" aria-label={t("Mode")}>
              <button aria-pressed={mode === "read"} onClick={() => setMode("read")}>{t("Read")}</button>
              <button aria-pressed={mode === "edit"} onClick={() => setMode("edit")}>{t("Change")}</button>
            </div>
          )}
          {log.length > 0 && <button className="icon-btn" onClick={() => { setLog([]); setSketches([]); setSketch(null); }} aria-label={t("New conversation")} title={t("New conversation")}><Icon name="refresh" /></button>}
          <button className="icon-btn" onClick={() => setOpen(false)} aria-label={t("Close")}><Icon name="close" /></button>
        </header>
        <div className="log" aria-live="polite">
          {log.length === 0 && (
            <div className="hello">
              <Mascot gesture={ai && !ai.enabled ? "setup" : "listening"} size={64} />
              <p>{t("I know the current state of your systems. Ask me anything – I can open pages, point at things, fill in forms and draw diagrams. In “Change” mode I prepare jobs for you to approve.")}</p>
              {ai && !ai.enabled && <p className="small muted">{t("AI is off: I answer with rules. You can turn it on in Settings → Zorec & AI.")}</p>}
            </div>
          )}
          {log.map((m) => m.note ? (
            <details key={m.id} className="msg note">
              <summary><Icon name="terminal" size={12} />{t("Results handed to Zorec")}</summary>
              <pre className="cmdout">{m.text}</pre>
            </details>
          ) : (
            <div key={m.id} className={`msg${m.role === "user" ? " me" : ""}`}>
              {m.role === "assistant" && m.answer && (
                <div className="meta">
                  {m.answer.source === "model" ? <><Icon name="spark" size={12} />{m.answer.model}{m.answer.seconds != null && ` · ${m.answer.seconds} s`}</> : t("rule based")}
                  {m.answer.used && m.answer.used.length > 0 && <span> · {t("looked up")}: {m.answer.used.map((u) => t(u)).join(", ")}</span>}
                </div>
              )}
              {m.offline && BrowserModel ? (
                <Suspense fallback={<Text text={m.text} />}>
                  <BrowserModel question={m.offline} sorry={m.text} answer={m.model} latest={m.id === log[log.length - 1]?.id}
                    onAnswer={(model) => setLog((l) => l.map((x) => (x.id === m.id ? { ...x, model } : x)))} />
                </Suspense>
              ) : <Text text={m.text} />}
              {m.done && m.done.length > 0 && (
                <ul className="did">{m.done.map((d, j) => <li key={j}><Icon name="check" size={12} />{d}</li>)}</ul>
              )}
              {m.answer && (m.answer.links.length > 0 || m.answer.actions.length > 0 || m.answer.ui?.some((u) => u.kind === "diagram")) && (
                <div className="chips">
                  {m.answer.links.map((l) => <a key={l.href} className="btn small" href={l.href.startsWith("#") ? l.href : href(l.href)}>{l.label}</a>)}
                  {m.answer.ui?.filter((u) => u.kind === "diagram").map((u, j) => (
                    <button key={`d${j}`} className="btn small" onClick={() => {
                      const at = sketches.findIndex((s) => s.source === u.value);
                      if (at >= 0) setSketch(at);
                      else { setSketches((s) => [...s, { label: u.label, source: u.value }]); setSketch(sketches.length); }
                    }}><Icon name="diagram" size={14} />{u.label || t("Diagram")}</button>
                  ))}
                  {m.answer.actions.filter((a) => !a.preview).map((a, j) => (
                    <button key={j} className="btn small primary" onClick={() => act(m.id, a)}><Icon name="arrow" size={14} />{a.title}</button>
                  ))}
                </div>
              )}
              {m.answer?.actions.filter((a) => a.preview).map((a, j) => (
                // A change Zorec checked already: what it would do, and one clear button.
                <div key={`p${j}`} className="card offer" data-testid="zorec-offer">
                  <b>{a.title}</b>
                  <pre className="offer-preview">{a.preview}</pre>
                  <button className="btn primary" onClick={() => act(m.id, a)}>
                    <Icon name="arrow" size={14} />{t("Prepare for approval")}
                  </button>
                </div>
              ))}
              {m.cmds?.map((c, i) => (
                <CommandCard key={i} c={c}
                  onRun={() => runCmd(m.id, i, true).then(() => followUp(m.id))}
                  onSkip={() => { patchCmd(m.id, i, { state: "skipped" }); followUp(m.id); }} />
              ))}
              {m.jobs?.map((id) => (
                <JobCard key={id} id={id} onState={setGesture} />
              ))}
            </div>
          ))}
          {busy && <div className="msg typing"><span /><span /><span /></div>}
          <div ref={end} />
        </div>
        <footer>
          <div className="chips">
            {chips.map((s) => <button key={s} onClick={() => ask(s)}>{s}</button>)}
          </div>
          <form className="ask" onSubmit={(e) => { e.preventDefault(); ask(text); }}>
            <label className="sr-only" htmlFor="zorec-q">{t("Question for Zorec")}</label>
            <textarea id="zorec-q" ref={input} rows={1} value={text} onChange={(e) => { setText(e.target.value); if (!busy && gesture !== "awaiting-approval") setGesture("listening"); }}
              onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(text); } }}
              placeholder={t("Ask about a service, device or job")} />
            <button className="btn primary icon" disabled={busy || !text.trim()} aria-label={t("Send")}><Icon name="send" size={16} /></button>
          </form>
        </footer>
      </aside>
    </>
  );
}
