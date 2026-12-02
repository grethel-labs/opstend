// The online demo: the real web app, answered in the browser from recordings of the
// demo server (web/scripts/online-demo.mjs). Nothing is sent anywhere. Jobs can be
// previewed and approved and appear to run; everything else that would change
// something says that the online demo cannot do it.
import type { Job } from "../api";
import { pickLang, type Lang } from "../languages";

const SORRY: Record<Lang, string> = {
  en: "The online demo cannot do this: no server runs here. `opstend demo` on your machine can.",
  de: "Das geht in der Online-Demo nicht: Hier läuft kein Server. Lokal geht alles mit `opstend demo`.",
  fr: "La démo en ligne ne peut pas faire cela : aucun serveur ne tourne ici. `opstend demo` sur votre machine le peut.",
  it: "La demo online non può farlo: qui non gira alcun server. `opstend demo` sulla tua macchina può.",
  es: "La demo en línea no puede hacer esto: aquí no funciona ningún servidor. `opstend demo` en tu máquina sí puede.",
};

type Answer = { status: number; body: unknown };
type Recording = { catalog: Record<string, string>; get: Record<string, Answer>; write: Record<string, Answer> };
type Emit = (event: { type: string }) => void;

let lang: Lang = pickLang(localStorage.getItem("opstend-demo-lang") ?? navigator.language);
const loaded = new Map<string, Promise<Recording>>();
const jobs = new Map<string, Job>(); // jobs made or changed in this tab
let emit: Emit = () => undefined;

/** What was asked for but never recorded; the browser test insists this stays empty. */
const misses: string[] = [];
(window as unknown as { demoMisses: string[] }).demoMisses = misses;

export function connect(listener: Emit) {
  emit = listener;
}

function recording(): Promise<Recording> {
  let found = loaded.get(lang);
  if (!found) {
    found = fetch(`${import.meta.env.BASE_URL}demo-data/${lang}.json`).then((r) => r.json() as Promise<Recording>);
    loaded.set(lang, found);
  }
  return found;
}

export const catalog = () => recording().then((r) => r.catalog);

/** The same request written the same way, however the page spelled it. */
export function key(path: string): string {
  const [route, query = ""] = path.split("?");
  const params = new URLSearchParams(query);
  const layers = params.get("layers");
  if (layers) params.set("layers", layers.split(",").sort().join(","));
  params.sort();
  const rest = params.toString();
  return decodeURIComponent(route) + (rest ? `?${rest}` : "");
}

/** Which recorded write answers this one: the path and what it asks for. */
export function writeKey(method: string, path: string, body: unknown): string {
  const b = (body ?? {}) as Record<string, unknown>;
  const steps = b.steps as { action?: string }[] | undefined;
  const asks = b.action ?? b.adapter ?? steps?.[0]?.action ?? "";
  return `${method} ${key(path)}${asks ? ` ${String(asks)}` : ""}`;
}

const sorry = () => ({
  status: 409,
  body: {
    detail: SORRY[lang],
  },
});

function run(job: Job) {
  const at = () => new Date().toISOString();
  const set = (state: string, step: string) => {
    jobs.set(job.id, { ...job, state, approved_by: "Demo", updated_at: at(), steps: job.steps.map((s) => ({ ...s, state: step })) });
    emit({ type: "job" });
  };
  set("running", "running");
  window.setTimeout(() => set("succeeded", "succeeded"), 1800);
}

function withJobs(list: Job[]): Job[] {
  const known = new Set(list.map((j) => j.id));
  const made = [...jobs.values()].filter((j) => !known.has(j.id)).reverse();
  return [...made, ...list.map((j) => jobs.get(j.id) ?? j)];
}

export async function answer(method: string, path: string, body: unknown): Promise<Answer> {
  const data = await recording();
  const wanted = key(path);
  if (method === "GET") {
    const one = wanted.match(/^\/api\/jobs\/([^/?]+)$/);
    if (one && jobs.has(one[1])) {
      const job = jobs.get(one[1]) as Job;
      const recorded = data.get[wanted]?.body as Record<string, unknown> | undefined;
      return { status: 200, body: recorded && "job" in recorded ? { ...recorded, job } : job };
    }
    const found = data.get[wanted] ?? data.get[wanted.split("?")[0]];
    if (!found) {
      misses.push(wanted);
      return sorry();
    }
    if (wanted.split("?")[0] === "/api/jobs" && Array.isArray(found.body)) {
      return { status: 200, body: withJobs(found.body as Job[]) };
    }
    return found;
  }
  if (method === "PUT" && wanted === "/api/session/lang") {
    lang = pickLang((body as { lang: string }).lang);
    localStorage.setItem("opstend-demo-lang", lang);
    return (await recording()).get["/api/session"];
  }
  const decision = wanted.match(/^\/api\/jobs\/([^/]+)\/(approve|reject)$/);
  if (decision) {
    const recorded = data.get[`/api/jobs/${decision[1]}`]?.body as { job?: Job } & Job | undefined;
    const job = jobs.get(decision[1]) ?? recorded?.job ?? recorded;
    if (!job) return sorry();
    if (decision[2] === "approve") run(job);
    else {
      jobs.set(job.id, { ...job, state: "rejected" });
      emit({ type: "job" });
    }
    return { status: 200, body: jobs.get(job.id) };
  }
  const found = data.write[writeKey(method, path, body)];
  if (!found) return sorry();
  const made = found.body as Partial<Job> | null;
  if (made && typeof made === "object" && made.id && made.fingerprint && made.steps) {
    jobs.set(made.id, made as Job);
    emit({ type: "job" });
  }
  return found;
}
