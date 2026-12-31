import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, onLive, type Job } from "../api";
import type { ModelAnswer } from "../demo/model/BrowserModel";
import { act as actOn, Button, Choice, Link, pageContext, useElement, usePage, ZorecButton, type Did, type Wanted } from "../elements";
import { TextBox } from "../elements/controls/native";
import { useProof } from "./ApprovalProof";
import { startTour } from "./Tour";
import { go, useCan, useData, useRoute, useT, useTn } from "../lib";
import { ONLINE_DEMO } from "../mode";
import { Reloader } from "../reload";
import { Diagram } from "./Diagram";
import { GESTURES, type Gesture } from "./mascot/art";
import { useGaze } from "./mascot/Mascot";
import { moodFor, RECOVERY_MS, SLEEP_AFTER_MS, type FleetState, type Mood } from "./mascot/status";
import { enter, leave, reduced } from "../look/motion";
import { areas } from "../look/nav";
import { type } from "../look/typing";
import { OnGround } from "../look/zorec/Figure";
import { MOODS } from "../look/zorec/moods";
import { Notes, type Step } from "../look/zorec/Notes";
import { cornerPose, windowPose } from "../look/zorec/poses";
import { Icon } from "./Icon";
import { Pill } from "./Pill";
import { useWholeValues } from "./jobFlow";
import { Text } from "./ZorecText";
import { named } from "./zorecNames";

type Ui = Wanted | (Omit<Wanted, "kind"> & { kind: "navigate" }) | (Omit<Wanted, "kind"> & { kind: "diagram" });
type Answer = {
  text: string; source: "rules" | "model"; model: string | null; provider: string | null; seconds: number | null;
  links: { label: string; href: string }[];
  actions: { title: string; action: string; params: Record<string, unknown>; tool?: string; preview?: string }[];
  used?: string[];
  ui: Ui[];
  commands?: Cmd[];
  /** Who else a change could mean, each with the question that says so. */
  choices?: { label: string; question: string }[];
  notice?: string;
  state?: "" | "missing-data" | "limit" | "offline";
  /** A diagnosis answered without the model, which can be asked to look closer. */
  deeper?: boolean;
};
type Cmd = {
  target: string; command: string; why: string; kind: "read_only" | "change" | "blocked"; decision: "run" | "confirm" | "blocked";
  state?: "waiting" | "running" | "done" | "skipped"; code?: number; output?: string;
};
type Msg = {
  id: string; role: "user" | "assistant"; text: string; answer?: Answer; /** What he did in the app; `no`: what he could not or may not do. */ done?: (string | { no: string })[]; jobs?: string[];
  cmds?: Cmd[]; round?: number; note?: boolean; followed?: boolean;
  /** The question a `deeper` answer was given to; gone once it was asked again. */
  again?: string;
  /** Online demo: the question nothing was recorded for, and the browser model's answer. */
  offline?: string; model?: ModelAnswer;
};

// Only the online demo build has it. The condition is written out so that the build of
// the app drops the import and none of its files (the model engine is 30 MB) ship there.
const BrowserModel = import.meta.env.VITE_ONLINE_DEMO === "1" ? lazy(() => import("../demo/model/BrowserModel")) : null;

/** A result as the log and later questions keep it: its first line and the end of the rest. */
const shortResult = (result: string) => {
  const at = result.indexOf("\n");
  return result.slice(0, at + 1) + result.slice(at + 1).slice(-2500);
};

function targetLabel(target: string) {
  const [kind, ...rest] = target.split(":");
  if (kind === "container") return `${rest[rest.length - 1]} @ ${rest.slice(0, -1).join(":").replace(/^linux:/, "")}`;
  return rest.join(":").replace(/^linux:/, "");
}

let seq = 0;
const newId = () => `${Date.now().toString(36)}-${(seq++).toString(36)}`;
type Status = {
  mode: "rules" | "model"; reason: string; model?: string | null; enabled: boolean; share_typed?: boolean; capabilities: string[];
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

const wait = (ms: number) => new Promise((r) => window.setTimeout(r, ms));
const glide = () => (reduced() ? "auto" : "smooth") as ScrollBehavior;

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

const SEEN = "opstend.zorec.seen";

/** On the first visit of a day he greets, until the person presses something. */
function useGreets(): boolean {
  const [greets, setGreets] = useState(() => localStorage.getItem(SEEN) !== new Date().toDateString());
  // Before he is seen, so that not even the first key is missed.
  useLayoutEffect(() => {
    if (!greets) return undefined;
    localStorage.setItem(SEEN, new Date().toDateString());
    const over = () => setGreets(false);
    window.addEventListener("pointerdown", over);
    window.addEventListener("keydown", over);
    return () => {
      window.removeEventListener("pointerdown", over);
      window.removeEventListener("keydown", over);
    };
  }, [greets]);
  return greets;
}

/** Whether the person is in a field he must not see: a password, a secret. */
function useSecret(): boolean {
  const [secret, setSecret] = useState(false);
  useEffect(() => {
    const look = () => setSecret(Boolean(document.activeElement?.matches('input[type="password"], [data-zorec-private], [data-zorec-private] *')));
    const later = () => window.setTimeout(look);
    document.addEventListener("focusin", look);
    document.addEventListener("focusout", later);
    return () => {
      document.removeEventListener("focusin", look);
      document.removeEventListener("focusout", later);
    };
  }, []);
  return secret;
}

/** How long he looks pleased about an answer before he listens again. */
const PLEASED_MS = 2000;

function usePleased(gesture: Gesture): boolean {
  const [pleased, setPleased] = useState(false);
  useEffect(() => {
    setPleased(gesture === "answered");
    if (gesture !== "answered") return undefined;
    const id = window.setTimeout(() => setPleased(false), PLEASED_MS);
    return () => window.clearTimeout(id);
  }, [gesture]);
  return pleased;
}

/** What he says. `fresh`: it was not seen before, so it is typed; `onSeen` when that begins. */
function Says({ fresh, onSeen, children }: { fresh: boolean; onSeen: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!fresh) return undefined;
    onSeen();
    return type(ref.current!);
  }, []);
  return <div ref={ref} className="says">{children}</div>;
}

const done = { ok: true } as const;

// --- executions started from the chat --------------------------------------------------

/** Why a press was refused, under its button. Its room is kept, so nothing moves when it comes. */
function Refusal({ lines }: { lines: string[] }) {
  return <p className="refused" role="status" tabIndex={lines.length ? 0 : undefined}>{lines.join(" · ")}</p>;
}

function CommandCard({ id, c, onRun, onSkip }: { id: string; c: Cmd; onRun: () => void; onSkip: () => void }) {
  const t = useT();
  const kindLabel = { read_only: t("read-only"), change: t("changes something"), blocked: t("blocked") }[c.kind];
  return (
    <div className={`cmdcard ${c.kind} ${c.state ?? "waiting"}`} data-testid="zorec-command">
      <div className="row">
        <Icon name="terminal" size={14} />
        <span className="small muted ellipsis">{targetLabel(c.target)}</span>
        <span className={`pill ${c.kind === "read_only" ? "ok" : c.kind === "change" ? "warn" : "bad"}`}>{kindLabel}</span>
        <span className="spacer" />
        {c.state === "running" && <span className="pill info">{t("running")}</span>}
        {c.state === "done" && <span className={`pill ${c.code === 0 ? "ok" : "bad"}`}>{t("exit {code}", { code: c.code })}</span>}
        {c.state === "skipped" && c.kind !== "blocked" && <span className="pill plain">{t("skipped")}</span>}
      </div>
      <code className="cmd">$ {c.command}</code>
      {c.why && <div className="small muted">{c.why}</div>}
      {c.kind === "blocked" && <div className="small warn-text">{t("Blocked: this could destroy data or weaken security. It does not run.")}</div>}
      {c.state === "waiting" && c.decision === "confirm" && (
        <div className="row">
          <Button id={`${id}/run`} name={t("Run")} action="run" call="POST /api/zorec/run" effect="change" by="person" look="primary" small icon="play" onPress={async () => { onRun(); return done; }} />
          <Button id={`${id}/skip`} name={t("Skip")} effect="look" look="quiet" small onPress={onSkip} />
        </div>
      )}
      {c.output !== undefined && c.output !== "" && <pre className="cmdout">{c.output.slice(-6000)}</pre>}
    </div>
  );
}

const JOB_GESTURES: Record<string, Gesture> = {
  previewed: "awaiting-approval", awaiting_approval: "awaiting-approval", scheduled: "awaiting-approval",
  running: "executing", verifying: "verifying", succeeded: "ready", failed: "failed", rolled_back: "recovered",
};

function JobCard({ id, onState, onShown }: { id: string; onState: (gesture: Gesture) => void; /** It has its full height now. */ onShown: () => void }) {
  const t = useT();
  const [job, setJob] = useState<Job | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const proof = useProof(`zorec/job/${id}/proof`, job);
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
  const whole = useWholeValues(job);
  const loaded = job !== null;
  useEffect(() => {
    if (loaded) onShown();
  }, [loaded, whole.length]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!job) return <div className="jobcard small muted">{t("Loading …")}</div>;

  async function decide(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      if (approve) {
        await api.post(`/api/jobs/${id}/approve`, { fingerprint: job!.fingerprint, ...proof.body });
        proof.forget();
      } else await api.post(`/api/jobs/${id}/reject`, { reason: "Zorec chat" });
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
    return done;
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
            <span className="dot">{s.state === "succeeded" ? "✓" : s.state === "running" ? "→" : s.state === "failed" ? "!" : i + 1}</span>
            <div>{whole[i] ?? (s.title || s.effect)}{s.error && <div className="small warn-text">{s.error}</div>}</div>
          </li>
        ))}
      </ol>
      {error && <div className="small warn-text">{error}</div>}
      {proof.fields}
      {job.state === "awaiting_approval" && (
        <div className="row">
          <Button id={`zorec/job/${id}/approve`} name={t("Approve and run")} action="approve" call="POST /api/jobs/{}/approve" effect="change" by="person" look="primary" small icon="play" busy={busy} onPress={() => decide(true)} />
          <Button id={`zorec/job/${id}/reject`} name={t("Reject")} action="reject" call="POST /api/jobs/{}/reject" effect="change" by="person" look="quiet" small busy={busy} onPress={() => decide(false)} />
          <Link id={`zorec/job/${id}/details`} name={t("Details")} to={`/jobs/${id}`} look="quiet" small />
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
  const page = usePage();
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
  const panel = useRef<HTMLElement>(null);
  /** The answer that is on its way: its notes stand where it will be typed. */
  const [pending, setPending] = useState<string | null>(null);
  /** What he says he is doing for it, and how to stop every question that is still open. */
  const [steps, setSteps] = useState<Step[]>([]);
  const running = useRef(new Set<AbortController>());
  /** Why a press was refused, by button. Apart from the log, whose changes scroll the view. */
  const [refused, setRefused] = useState<Record<string, string>>({});
  /** Answers nobody has seen yet. */
  const fresh = useRef(new Set<string>());
  /** The focus was in his window as it closed, so it goes back to him. */
  const refocus = useRef(false);
  const [pointing, setPointing] = useState(false);
  const secret = useSecret();
  const greets = useGreets();
  const pleased = usePleased(gesture);
  useGaze(open);
  const caps = new Set(ai?.capabilities ?? []);
  const logRef = useRef<Msg[]>(log);
  logRef.current = log;

  const toEnd = () => end.current?.scrollIntoView({ block: "end", behavior: glide() });
  useEffect(() => {
    try {
      sessionStorage.setItem(STORE, JSON.stringify(log.slice(-30)));
    } catch {
      /* ignore */
    }
    toEnd();
  }, [log, open, pending]);

  const focusQuestion = () => document.getElementById("zorec-q")?.focus();
  useEffect(() => {
    if (!asked) return;
    setText(asked.text);
    setOpen(true);
    focusQuestion();
  }, [asked]);

  useLayoutEffect(() => {
    document.body.classList.toggle("zorec-open", open);
    if (!open) {
      if (refocus.current) document.querySelector<HTMLElement>(".zorec-fab")?.focus();
      refocus.current = false;
      return;
    }
    enter(panel.current!, window.innerWidth < 700 ? "sheet" : "window");
    focusQuestion();
  }, [open]);

  const close = useCallback(async () => {
    const node = panel.current;
    if (!node || node.dataset.leave !== undefined) return;
    const inside = node.contains(document.activeElement) || document.activeElement === document.body;
    await leave(node);
    refocus.current = inside;
    setOpen(false);
  }, []);
  /** To a page or the tour: they are seen better without his window, on a phone only so. */
  const leaveFor = async (there: () => void) => {
    await close();
    there();
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && e.shiftKey) {
        e.preventDefault();
        if (panel.current) void close();
        else setOpen(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const note = (id: string, line: string | { no: string }) =>
    setLog((l) => l.map((m) => (m.id === id ? { ...m, done: [...(m.done ?? []), line] } : m)));

  /** What he did on the page, as a line under his answer. */
  function lineOf(did: Did): string | { no: string } {
    const { thing } = did;
    switch (did.did) {
      case "showed": return t("Showed {thing}", { thing });
      case "used": return t("Pressed {thing}", { thing });
      case "filled": return t("Filled in {field} – check before you send", { field: thing });
      case "prepared": return t("Prepared {thing} – it waits for your approval", { thing });
      case "waits": return t("Opened {thing} – only you can confirm it", { thing });
      case "refused": return { no: t("{thing} – not done: {reason}", { thing, reason: did.reason }) };
    }
  }

  async function perform(index: string, ui: Ui[]) {
    if (!ui.length) return;
    setGesture("executing");
    for (const u of ui) {
      if (u.kind === "navigate") {
        go(u.target.replace(/^#/, ""));
        const area = areas(t, true).find((a) => a.path === u.target.replace(/^#/, "").split("?")[0]);
        note(index, t("Opened {page}", { page: u.label || area?.name || u.target }));
      } else if (u.kind === "diagram") {
        setSketches((s) => {
          setSketch(s.length);
          return [...s, { label: u.label || t("Diagram"), source: u.value }];
        });
        note(index, t("Drew {name}", { name: u.label || t("a diagram") }));
      } else {
        const did = await actOn(page, u, setPointing);
        note(index, lineOf(did));
        if (did.did === "waits") void did.later?.then((ended) => ended && note(index, lineOf(ended)));
        if (did.did === "prepared") setLog((l) => l.map((m) => (m.id === index ? { ...m, jobs: [...(m.jobs ?? []), did.job] } : m)));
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
      patchCmd(id, i, { state: "done", code: r.code, output: (r.stdout + (r.stderr ? `\n${r.stderr}` : "")).trim().slice(-90_000) }); // the API takes 100 000 characters a result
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
    // One per command: the server cuts each to what the model takes and keeps its first line.
    const results = ran.map((c) => `$ ${c.command.replace(/\s*\n\s*/g, " ")}   (${targetLabel(c.target)}, exit ${c.code})\n${c.output ?? ""}`);
    await ask(t("Results of the commands:"), { note: true, round, results });
  }

  async function runAll(id: string, cmds: Cmd[]) {
    for (const [i, c] of cmds.entries()) {
      if (c.decision === "run" && c.state === "waiting") await runCmd(id, i, false, c);
    }
    await followUp(id);
  }

  /** `results`: what commands printed. It travels apart from the question, which only heads it. */
  async function ask(question: string, opts: { note?: boolean; round?: number; results?: string[]; deeper?: boolean } = {}) {
    const q = question.trim();
    if (!q) return;
    if (!opts.note) setText("");
    const history = logRef.current.slice(-20).map((m) => ({ role: m.role, content: m.text }));
    setLog((l) => [...l, { id: newId(), role: "user", text: [q, ...(opts.results ?? []).map(shortResult)].join("\n\n"), note: opts.note }]);
    setGesture("thinking");
    const id = newId();
    setPending(id);
    setSteps([]);
    const stopping = new AbortController();
    running.current.add(stopping);
    try {
      if (!page.settled()) await page.ready().catch(() => undefined); // then with what is there
      const answer = await api.post<Answer>("/api/zorec", {
        question: q, results: opts.results ?? [], mode, history, page: pageContext(page, route.path, route.params, ai?.share_typed === true),
        deeper: opts.deeper,
      }, { signal: stopping.signal, onLine: (line) => {
        if (line.type !== "step") return;
        const step = { id: String(line.n), text: String(line.text), state: line.state as Step["state"], at: new Date().toISOString() };
        setSteps((all) => (all.some((s) => s.id === step.id) ? all.map((s) => (s.id === step.id ? step : s)) : [...all, step]));
      } });
      fresh.current.add(id);
      const cmds = (answer.commands ?? []).map((c) => ({ ...c, state: c.decision === "blocked" ? "skipped" as const : "waiting" as const }));
      setPending(null);
      setLog((l) => [...l, { id, role: "assistant", text: answer.text, answer, cmds, round: opts.round ?? 0, again: answer.deeper ? q : undefined }]);
      await wait(0);
      if (answer.ui?.length) await perform(id, answer.ui);
      setGesture(answer.state || (cmds.some((c) => c.decision === "confirm") ? "awaiting-approval" : "answered"));
      if (cmds.length) await runAll(id, cmds);
    } catch (e) {
      if (stopping.signal.aborted) {
        // The person's own stop: said quietly, with the question back to change or send again.
        if (!opts.note) setText((now) => now || q);
        setPending(null);
        // (A follow-up reads what commands printed: those may have changed something.)
        setLog((l) => [...l, { id, role: "assistant", text: opts.results?.length ? t("Stopped.") : t("Stopped. Nothing was changed.") }]);
        setGesture("listening");
        return;
      }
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
      fresh.current.add(id);
      setPending(null);
      setLog((l) => [...l, { id, role: "assistant", text, offline }]);
      setGesture(failureGesture(e));
    } finally {
      running.current.delete(stopping);
    }
  }

  async function act(index: string, a: Answer["actions"][number], button: string) {
    const refuse = (e: unknown) => setRefused((r) => ({ ...r, [button]: String((e as Error).message) }));
    setRefused((r) => Object.fromEntries(Object.entries(r).filter(([of]) => of !== button)));
    if (a.tool) {
      try {
        const job = await api.post<Job>("/api/zorec/prepare", { tool: a.tool, arguments: a.params });
        setLog((l) => l.map((m) => (m.id === index ? { ...m, jobs: [...(m.jobs ?? []), job.id] } : m)));
      } catch (e) {
        refuse(e);
      }
      return;
    }
    if (a.action === "rollout.plan") return go("/updates");
    if (a.action === "deploy.analyze") return go(`/apps/new?repo=${encodeURIComponent(String(a.params.repo ?? ""))}`);
    const target = String(a.params.guest ?? a.params.device ?? a.params.host ?? a.params.service ?? a.params.workload ?? "fleet");
    try {
      const job = await api.post<Job>("/api/zorec/prepare", { job: { title: a.title, target, reason: "Zorec", steps: [{ action: a.action, params: a.params }] } });
      setLog((l) => l.map((m) => (m.id === index ? { ...m, jobs: [...(m.jobs ?? []), job.id] } : m)));
    } catch (e) {
      refuse(e);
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

  const asks = pending !== null;
  const words = [t("Ask Zorec"), t(MOODS[corner.mood].name), ...(corner.count > 0 ? [moodLabel(corner)] : [])].join(" · ");
  const question = useElement(open ? {
    id: "zorec/question", kind: "field", name: t("Question for Zorec"), value: text, share: "filled", state: text ? undefined : "empty",
    actions: [{ name: "set", effect: "draft", by: "person", input: { type: "string" }, run: async (value) => { setText(String(value)); return done; } }],
  } : null);

  if (!open) {
    return (
      <ZorecButton id="zorec" name={words} title={`${words} (Ctrl+Shift+K)`} mood={corner.mood} onPress={() => setOpen(true)}>
        <OnGround mood={corner.mood} size={FIGURE} follow
          pose={cornerPose({ mood: corner.mood, asks, secret, points: pointing, looks: section === "/network", greets })} />
      </ZorecButton>
    );
  }

  // Beside the pose of what happens in the conversation the ground keeps the mood of the
  // systems, except where the two are one thing.
  const pose = secret ? "looks-away" : pointing ? "points" : gesture === "answered" && !pleased ? "listens" : windowPose(shown);
  const mood = pose === "offline" ? "offline" : pose === "own-mistake" ? "embarrassed" : corner.mood;
  const openSketch = (label: string, source: string) => {
    const at = sketches.findIndex((s) => s.source === source);
    if (at < 0) setSketches((s) => [...s, { label, source }]);
    setSketch(at < 0 ? sketches.length : at);
  };
  const turns: (Msg & { pending?: boolean })[] = pending ? [...log, { id: pending, role: "assistant", text: "", pending: true }] : log;

  return (
    <>
      {sketch !== null && sketches[sketch] && (
        <aside className="zorec-canvas" aria-label={t("Diagram")}>
          <header>
            <Icon name="diagram" />
            <b style={{ flex: 1 }}>{sketches[sketch].label}</b>
            {sketches.length > 1 && (
              <Choice id="zorec/sketch" name={t("Diagram")} labelHidden look="chips" effect="look" value={String(sketch)} onChange={(at) => setSketch(Number(at))}
                options={sketches.map((s, i) => ({ value: String(i), name: `${i + 1}: ${s.label}` }))} />
            )}
            <Button id="zorec/sketch-close" name={t("Close")} effect="look" look="quiet" icon="close" iconOnly onPress={() => setSketch(null)} />
          </header>
          <Diagram source={sketches[sketch].source} ratio={4 / 3} label={sketches[sketch].label} />
        </aside>
      )}
      <aside ref={panel} className={`zorec${mode === "edit" ? " edit" : ""}`} aria-label="Zorec"
        onKeyDown={(e) => { if (e.key === "Escape" && !e.defaultPrevented) void close(); }}>
        <header>
          <span title={t(GESTURES[shown].title)} data-testid="zorec-gesture" data-gesture={shown}><OnGround mood={mood} pose={pose} size={56} /></span>
          <div className="zorec-who">
            <b>Zorec</b>
            <div className="small muted sub" title={ai?.reason}>{busy ? t("thinking …") : gesture === "executing" ? t("working in the app …") : modelLabel}</div>
          </div>
          <Button id="zorec/close" name={t("Close")} effect="look" look="quiet" icon="close" iconOnly onPress={close} />
          {/* The name and what he does have the first line to themselves; the rest stands below. */}
          <i className="zorec-break" />
          {canEdit && (caps.has("propose") || caps.has("execute")) && (
            <div className="seg">
              <Choice id="zorec/mode" name={t("Mode")} labelHidden look="chips" effect="look" value={mode} onChange={(next) => setMode(next as "read" | "edit")}
                options={[{ value: "read", name: t("Read") }, { value: "edit", name: t("Change") }]} />
            </div>
          )}
          <span className="zorec-tools">
            {log.length > 0 && <Button id="zorec/new" name={t("New conversation")} effect="look" look="quiet" icon="refresh" iconOnly onPress={() => { setLog([]); setSketches([]); setSketch(null); }} />}
            <Button id="zorec/sheet" name={t("Your fleet on one sheet")} effect="look" look="quiet" icon="map" iconOnly onPress={() => leaveFor(() => go("/sheet"))} />
            <Button id="zorec/tour" name={t("Tour with Zorec")} effect="look" look="quiet" icon="play" iconOnly onPress={() => leaveFor(startTour)} />
          </span>
        </header>
        <div className="log" role="log" aria-live="polite" aria-label={t("Conversation")} tabIndex={0}>
          {turns.length === 0 && (
            <div className="hello">
              <p>{t("I know the current state of your systems. Ask me anything – I can open pages, point at things, fill in forms and draw diagrams. In “Change” mode I prepare jobs for you to approve.")}</p>
              {ai && !ai.enabled && <p className="small muted">{t("AI is off: I answer with rules. You can turn it on in Settings → Zorec & AI.")}</p>}
            </div>
          )}
          {turns.map((m) => m.note ? (
            <details key={m.id} className="msg note">
              <summary><Icon name="terminal" size={12} />{t("Results handed to Zorec")}</summary>
              <pre className="cmdout">{m.text}</pre>
            </details>
          ) : (
            <div key={m.id} className={`msg${m.role === "user" ? " me" : ""}`}>
              {m.pending ? <Notes steps={steps} />
                : m.role === "user" ? <Text text={m.text} />
                  : (
                    <Says fresh={fresh.current.has(m.id)} onSeen={() => fresh.current.delete(m.id)}>
                      {m.offline && BrowserModel ? (
                        <Suspense fallback={<Text text={m.text} />}>
                          <BrowserModel id={`zorec/${m.id}/model`} question={m.offline} sorry={m.text} answer={m.model} latest={m.id === log[log.length - 1]?.id}
                            onAnswer={(model) => setLog((l) => l.map((x) => (x.id === m.id ? { ...x, model } : x)))} />
                        </Suspense>
                      ) : <Text text={m.text} />}
                    </Says>
                  )}
              {!!m.answer?.notice && <p className="notice" data-testid="zorec-notice">{m.answer.notice}</p>}
              {m.role === "assistant" && m.answer && (
                <div className="meta">
                  {m.answer.source === "model" ? <><Icon name="spark" size={12} />{m.answer.model}{m.answer.seconds != null && ` · ${m.answer.seconds} s`}</> : t("rule based")}
                  {m.answer.used && m.answer.used.length > 0 && <span> · {t("looked up")}: {m.answer.used.map((u) => t(u)).join(", ")}</span>}
                </div>
              )}
              {m.done && m.done.length > 0 && (
                <ul className="did">{m.done.map((d, j) => <li key={j}><Icon name={typeof d === "string" ? "check" : "info"} size={12} />{typeof d === "string" ? d : d.no}</li>)}</ul>
              )}
              {m.answer && (m.answer.links.length > 0 || m.answer.actions.length > 0 || m.again || m.answer.ui?.some((u) => u.kind === "diagram")) && (
                <div className="chips">
                  {named(m.answer.links, (l) => l.href).map(([as, l]) => <Link key={as} id={`zorec/${m.id}/link/${as}`} name={l.label} to={l.href.replace(/^#/, "")} look="plain" small />)}
                  {named(m.answer.ui?.filter((u) => u.kind === "diagram") ?? [], (u) => u.label ?? "").map(([as, u]) => (
                    <Button key={as} id={`zorec/${m.id}/diagram/${as}`} name={u.label || t("Diagram")} effect="look" small icon="diagram" onPress={() => openSketch(u.label || t("Diagram"), u.value)} />
                  ))}
                  {m.again && (
                    <Button id={`zorec/${m.id}/deeper`} name={t("Ask in more detail")} effect="look" small onPress={async () => {
                      const again = m.again as string;
                      setLog((l) => l.map((x) => (x.id === m.id ? { ...x, again: undefined } : x)));
                      await ask(again, { deeper: true });
                      return done;
                    }} />
                  )}
                  {named(m.answer.actions.filter((a) => !a.preview), (a) => a.title).map(([as, a]) => (
                    <Button key={as} id={`zorec/${m.id}/do/${as}`} name={a.title} effect="change" look="primary" small icon="arrow" onPress={async () => { await act(m.id, a, `zorec/${m.id}/do/${as}`); return done; }} />
                  ))}
                </div>
              )}
              {named(m.answer?.actions.filter((a) => !a.preview) ?? [], (a) => a.title).length > 0 && (
                <Refusal lines={named(m.answer?.actions.filter((a) => !a.preview) ?? [], (a) => a.title).flatMap(([as, a]) => {
                  const why = refused[`zorec/${m.id}/do/${as}`];
                  return why ? [`${a.title}: ${why}`] : [];
                })} />
              )}
              {named(m.answer?.actions.filter((a) => a.preview) ?? [], (a) => a.title).map(([as, a]) => (
                // A change Zorec checked already: what it would do, and one clear button.
                <div key={as} className="offer" data-testid="zorec-offer">
                  <b>{a.title}</b>
                  <pre className="offer-preview">{a.preview}</pre>
                  <Button id={`zorec/${m.id}/prepare/${as}`} name={t("Prepare for approval")} effect="change" look="primary" icon="arrow" onPress={async () => { await act(m.id, a, `zorec/${m.id}/prepare/${as}`); return done; }} />
                  <Refusal lines={refused[`zorec/${m.id}/prepare/${as}`] ? [refused[`zorec/${m.id}/prepare/${as}`]] : []} />
                </div>
              ))}
              {!busy && !!m.answer?.choices?.length && (
                <div className="chips" data-testid="zorec-choices">
                  {named(m.answer.choices, (c) => c.label).map(([as, c]) => (
                    <Button key={as} id={`zorec/${m.id}/choice/${as}`} name={c.label} effect="look" small onPress={() => ask(c.question)} />
                  ))}
                </div>
              )}
              {named(m.cmds ?? [], (c) => `${targetLabel(c.target)}/${c.command}`).map(([as, c], i) => (
                <CommandCard key={as} id={`zorec/${m.id}/command/${as}`} c={c}
                  onRun={() => runCmd(m.id, i, true).then(() => followUp(m.id))}
                  onSkip={() => { patchCmd(m.id, i, { state: "skipped" }); followUp(m.id); }} />
              ))}
              {m.jobs?.map((id) => (
                <JobCard key={id} id={id} onState={setGesture} onShown={toEnd} />
              ))}
            </div>
          ))}
          <div ref={end} />
        </div>
        <footer>
          <div className="chips">
            {!busy && chips.map((s, i) => <Button key={s} id={`zorec/suggestion/${PLACES[i]}`} name={s} effect="look" small onPress={() => ask(s)} />)}
          </div>
          <form className="ask" onSubmit={(e) => { e.preventDefault(); if (!busy) void ask(text); }}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && e.target instanceof HTMLTextAreaElement) { e.preventDefault(); if (!busy) void ask(text); } }}>
            <label className="sr-only" htmlFor="zorec-q">{t("Question for Zorec")}</label>
            <TextBox el={question} id="zorec-q" lines={1} value={text} placeholder={t("Ask about a service, device or job")}
              onText={(next) => { setText(next); if (!busy && gesture !== "awaiting-approval") setGesture("listening"); }} />
            {busy ? (
              // Two keys: a press on Stop must not leave behind the same button as "Send", which would ask again.
              <Button key="stop" id="zorec/stop" name={t("Stop")} effect="look" look="primary" icon="stop" iconOnly onPress={() => { running.current.forEach((c) => c.abort()); focusQuestion(); }} />
            ) : (
              <Button key="send" id="zorec/send" name={t("Send")} effect="look" look="primary" icon="send" iconOnly submit disabled={!text.trim() && t("Type a question first.")} onPress={() => ask(text)} />
            )}
          </form>
        </footer>
      </aside>
    </>
  );
}

/** The size of the figure in the corner, in pixels; `--zorec-room` in frame.css goes with it. */
const FIGURE = 72;
/** The suggestions have fixed places. */
const PLACES = ["first", "second", "third"];
