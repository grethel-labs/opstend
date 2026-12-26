import { useState } from "react";
import { api, type Job } from "../api";
import { Empty, Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Fact, Facts, Field, Link, List, Section, State, Switch, type ActionResult, type Tone } from "../elements";
import { go, useCan, useData, useLang, useRoute, useT, when, useTn } from "../lib";
import { Flow, Stations } from "../look/drawings";
import "../shop/shop.css";
import { sourceLine, type SourceBuildSpec } from "../components/SourceBuild";
import { checkTarget, type CheckSpec } from "../components/AppControls";

type BuildState = "proposed" | "running" | "needs-input" | "passed" | "failed" | "cancelled" | "interrupted";
type WriterModel = { available: boolean; label: string; local: boolean; reason: string };
type Summary = { id: string; name: string; adapter_id: string; state: BuildState; attempts: number; max_attempts: number; updated_at: string; adapter_status: string | null };
type Attempt = {
  number: number; verdict: "writing" | "testing" | "invalid" | "needs-input" | "failed" | "passed"; summary: string; adapter_yaml: string;
  problems: { text: string }[]; error: string; checks: { name: string; ok: boolean; detail: string }[];
  containers: { name: string; status: string; exit: number; restarts: number; oom: boolean }[]; logs: Record<string, string>;
};
type Draft = {
  id: string; name: string; description: string; status: string; notes: string[];
  services: { name: string; image: string | null; ports: { container: number; exposure: string }[]; volumes: { name: string; path: string; backup: boolean }[] }[];
  settings: { name: string; label: string; type: string; required: boolean; generate: boolean; template: string | null }[];
  devices: { kind: string; reason: string }[]; network: { egress: string; egress_hosts: string[] };
  build?: SourceBuildSpec | null;
  resources: { cpus: number; memory_mb: number; storage_gb: number }; tests: CheckSpec[];
  actions?: { label: string; service: string; command: string[] }[];
};
type Page = { url: string; found_in: string; title: string; error: string; chars: number; shortened: boolean };
type Build = Omit<Summary, "attempts"> & {
  repo: string | null; revision: string | null; files: string[]; pages: Page[]; model: string; message: string; host_name: string | null;
  attempts: Attempt[]; unknown_images: string[]; unknown_hosts?: string[]; requested_by: string; adapter: Draft | null;
};
type RuleDraft = { adapter: { id: string; name: string; origin: string | null; notes: string[]; services: { name: string }[]; settings: unknown[]; build?: SourceBuildSpec | null }; questions: string[] };

const BUILD_TONE: Record<BuildState, Tone> = { proposed: "warn", running: "info", "needs-input": "warn", passed: "ok", failed: "bad", cancelled: "plain", interrupted: "plain" };
const ATTEMPT_TONE: Record<Attempt["verdict"], Tone> = { writing: "info", testing: "info", invalid: "bad", "needs-input": "warn", failed: "bad", passed: "ok" };
const WAITS: BuildState[] = ["proposed", "needs-input"];
const LIVE = ["adapter_build", "job"];
const buildPage = (job: Job) => `/apps/builds/${String(job.steps[0]?.params.build)}`;

function useWords() {
  const t = useT();
  return {
    state: (s: BuildState) => ({ proposed: t("Waits for approval"), running: t("In progress"), "needs-input": t("Needs your decision"), passed: t("Passed"), failed: t("Not finished"), cancelled: t("Cancelled"), interrupted: t("Interrupted") })[s],
    verdict: (v: Attempt["verdict"]) => ({ writing: t("The model is writing"), testing: t("Running in the sandbox"), invalid: t("Not accepted"), "needs-input": t("Needs your decision"), failed: t("Did not pass"), passed: t("Passed") })[v],
  };
}

/** Add any software: a model writes the adapter, or fixed rules draft it. */
export function AddSoftware() {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const words = useWords();
  const canAct = useCan("operator");
  const { params } = useRoute();
  const { data } = useData<{ model: WriterModel; builds: Summary[] }>("/api/adapter-builds", LIVE);
  const [repo, setRepo] = useState(params.get("repo") ?? "");
  const [notes, setNotes] = useState("");
  const [name, setName] = useState("");
  const [pages, setPages] = useState("");
  const [readmeLinks, setReadmeLinks] = useState(true);
  const [busy, setBusy] = useState<"ai" | "rules" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState<RuleDraft | null>(null);
  const flow = useJobFlow(buildPage);

  async function run(kind: "ai" | "rules", action: () => Promise<void>): Promise<ActionResult> {
    setBusy(kind);
    setError(null);
    try {
      await action();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    } finally {
      setBusy(null);
    }
  }
  const build = () => run("ai", async () => {
    const made = await api.post<{ build: string; job: Job }>("/api/adapter-builds", { repo: repo || null, notes, name: name || null, pages: pages.split(/\s+/).filter(Boolean), readme_links: readmeLinks });
    await flow.start(async () => made.job);
  });
  const byRules = () => run("rules", async () => setDraft(await api.post<RuleDraft>("/api/catalog/draft", { repo })));

  if (!data) return <Loading />;
  const ready = data.model.available && (repo.trim() !== "" || (notes.trim() !== "" && name.trim() !== ""));
  const waiting = data.builds.filter((b) => WAITS.includes(b.state));
  const settled = data.builds.filter((b) => !WAITS.includes(b.state));
  const row = (b: Summary) => (
    <div className="item">
      <div className="row between"><Link id={`new/builds/${b.id}/open`} name={b.name} to={`/apps/builds/${b.id}`} small look="quiet" /><State tone={BUILD_TONE[b.state]}>{words.state(b.state)}</State></div>
      <span className="small muted">{tn("{count} attempt", "{count} attempts", b.attempts)} · {when(b.updated_at, lang)}{b.adapter_status === "approved" ? ` · ${t("approved")}` : ""}</span>
    </div>
  );
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id="new/back" name={t("Applications")} to="/apps" /></div>
          <h1>{t("Add any software")}</h1>
          <p className="muted">{t("A model reads the project and writes an adapter. OpsTend tries it in a sealed sandbox, and the model improves it until the checks pass. You approve the result.")}</p>
        </div>
        {canAct && <Link id="new/write" name={t("Write the adapter yourself")} to="/apps/write" look="plain" icon="link" />}
      </div>
      {waiting.length > 0 && (
        <Section id="new/waiting" name={t("Waits for you")} flush>
          <List id="new/waiting/list" name={t("Waits for you")} items={waiting} idOf={(b) => b.id} nameOf={(b) => b.name}>{row}</List>
        </Section>
      )}
      <Flow label={t("From the project to an application: the model writes an adapter, a sealed sandbox tries it, you approve it.")}
        stages={[{ things: [{ key: "project", name: t("Project") }] }, { things: [{ key: "model", name: t("Model writes the adapter") }] }, { things: [{ key: "sandbox", name: t("Sealed sandbox") }] }, { things: [{ key: "you", name: t("You approve") }] }]} />
      {canAct && (
        <Section id="new/from" name={t("From a project")}>
          <form onSubmit={(e) => { e.preventDefault(); if (ready && busy === null) void build(); }}>
          <div className="stack">
            <Field id="new/from/repo" name={t("Public repository on GitHub, GitLab.com, or Codeberg")} field="repo" value={repo} onChange={setRepo} placeholder="https://github.com/owner/repo" />
            <div><Button id="new/from/example" name={t("Load example")} look="quiet" effect="draft" onPress={async () => { setRepo("https://github.com/workshop/weather-station"); return { ok: true }; }} /></div>
            <details>
              <summary>{t("No repository, or something to add? Paste the installation instructions")}</summary>
              <div className="stack">
                <Field id="new/from/notes" name={t("Installation instructions")} field="notes" lines={6} value={notes} onChange={setNotes} placeholder={"docker run -p 8080:80 -v data:/data example/app:2"} />
                <Field id="new/from/name" name={t("Name of the software")} field="software-name" value={name} onChange={setName} />
              </div>
            </details>
            <details>
              <summary>{t("Documentation on other web sites")}</summary>
              <div className="stack">
                <div className="small muted">{t("OpsTend reads up to four pages, as text only, from public addresses. The model gets them as information, never as instructions; images that only a page names still need your approval.")}</div>
                <Field id="new/from/pages" name={t("Addresses of documentation pages, one per line")} field="pages" lines={3} value={pages} onChange={setPages} placeholder="https://docs.example.org/install" />
                <Switch id="new/from/readme-links" name={t("Also read the installation pages the README links to")} field="readme-links" on={readmeLinks} onChange={setReadmeLinks} />
              </div>
            </details>
            {data.model.available ? (
              <p className="small muted">{data.model.local
                ? t("Written by {model} in your own network.", { model: data.model.label })
                : t("Written by {model}. The project files and sandbox logs are sent to this provider.", { model: data.model.label })}</p>
            ) : (
              <div className="banner warn">{data.model.reason} <Link id="new/from/ai-settings" name={t("AI settings")} to="/settings/ai" /></div>
            )}
            {error && <div className="banner warn">{error}</div>}
          </div>
          <div className="app-step-bar">
            <Button id="new/from/build" name={busy === "ai" ? t("Reading …") : t("Build the adapter with AI")} icon="plus" look="primary" effect="change" disabled={(!ready || busy !== null) && t("Give a repository, or instructions and a name.")} submit onPress={build} />
            <Button id="new/from/rules" name={busy === "rules" ? t("Reading …") : t("Without AI: draft with fixed rules")} effect="change" call="POST /api/catalog/draft" asks={t("OpsTend reads {repository} to draft an adapter.", { repository: repo })} disabled={(!repo || busy !== null) && t("Give a repository.")} onPress={byRules} />
          </div>
          </form>
        </Section>
      )}
      {draft && (
        <Section id="new/draft" name={t("Draft: {name}", { name: draft.adapter.name })} sub={draft.adapter.origin ?? ""}>
          <div className="stack">
            {draft.questions.map((q, i) => <div key={i} className="banner warn">{q}</div>)}
            {draft.adapter.notes.map((q, i) => <div key={i} className="banner">{q}</div>)}
            <p className="small">{t("Services")}: {draft.adapter.services.map((s) => s.name).join(", ")} · {t("Settings")}: {draft.adapter.settings.length}</p>
            {draft.adapter.build && <p className="small">{t("Built from source")}: <span className="mono">{sourceLine(draft.adapter.build)}</span> · {t("The build may reach")}: {draft.adapter.build.egress_hosts.join(", ") || t("Nothing")}</p>}
            <div><Link id="new/draft/sandbox" name={t("Test in a sandbox")} to={`/apps/install/${draft.adapter.id}`} look="primary" /></div>
          </div>
        </Section>
      )}
      <Section id="new/builds" name={t("Adapter builds")} flush>
        {settled.length === 0 ? <Empty>{data.builds.length === 0 ? t("No adapter has been built yet.") : t("The builds that wait for you are at the top.")}</Empty>
          : <List id="new/builds/list" name={t("Adapter builds")} items={settled} idOf={(b) => b.id} nameOf={(b) => b.name}>{row}</List>}
      </Section>
      {flow.dialog}
    </>
  );
}

function AttemptCard({ attempt, open }: { attempt: Attempt; open: boolean }) {
  const t = useT();
  const tn = useTn();
  const words = useWords();
  const bad = attempt.containers.filter((c) => c.status !== "running" || c.restarts > 0 || c.oom);
  return (
    <details className="item" open={open}>
      <summary className="row between"><b>{t("Attempt {number}", { number: attempt.number })}</b><State tone={ATTEMPT_TONE[attempt.verdict]}>{words.verdict(attempt.verdict)}</State></summary>
      {attempt.summary && <p className="small"><span className="muted">{t("The model says:")}</span> {attempt.summary}</p>}
      {attempt.problems.length > 0 && <ul className="small">{attempt.problems.map((p, i) => <li key={i}>{p.text}</li>)}</ul>}
      {attempt.error && <div className="banner warn small">{attempt.error}</div>}
      {attempt.checks.map((c, i) => <div key={i} className="row between small"><span>{c.name}{c.detail ? <span className="muted"> · {c.detail}</span> : null}</span><State tone={c.ok ? "ok" : "bad"}>{c.ok ? t("passed") : t("failed")}</State></div>)}
      {bad.map((c) => <div key={c.name} className="small muted">{c.name}: {t(c.status)}, {tn("exit code {code}, {count} restart", "exit code {code}, {count} restarts", c.restarts, { code: c.exit, count: c.restarts })}{c.oom ? ` · ${t("out of memory")}` : ""}</div>)}
      {Object.keys(attempt.logs).length > 0 && (
        <details><summary className="small">{t("Last log lines")}</summary>{Object.entries(attempt.logs).map(([service, text]) => <div key={service}><span className="small muted">{service}</span><pre className="cmdout">{text}</pre></div>)}</details>
      )}
      {attempt.adapter_yaml && <details><summary className="small">{t("This draft")}</summary><pre className="cmdout">{attempt.adapter_yaml}</pre></details>}
    </details>
  );
}

/** What an adapter would get, in plain words, before anyone approves it. */
function AdapterFacts({ base, adapter }: { base: string; adapter: Draft }) {
  const t = useT();
  const open = adapter.services.flatMap((s) => s.ports.filter((p) => p.exposure !== "internal").map((p) => `${s.name}:${p.container}`));
  const kept = adapter.services.flatMap((s) => s.volumes.filter((v) => v.backup).map((v) => v.path));
  const asked = adapter.settings.filter((s) => s.type === "secret" && s.required && !s.generate && !s.template);
  const unseen = adapter.settings.filter((s) => s.type === "secret" && s.generate);
  const rows: [string, string, string][] = [
    ["images", t("Images that will run"), adapter.services.map((s) => s.image ?? t("{service}: built from source", { service: s.name })).join(", ")],
    ...(adapter.build ? [["source", t("Built from source"), sourceLine(adapter.build)], ["reach", t("The build may reach"), adapter.build.egress_hosts.join(", ") || t("Nothing")]] as [string, string, string][] : []),
    ["ports", t("Reachable in your network"), open.join(", ") || t("Nothing")],
    ["internet", t("Internet"), adapter.network.egress === "none" ? t("No internet") : adapter.network.egress_hosts.join(", ")],
    ["devices", t("Devices"), adapter.devices.map((d) => d.kind.toUpperCase()).join(", ") || t("None")],
    ["data", t("Data to keep"), kept.join(", ") || t("None")],
    ["asked", t("You will be asked for"), asked.map((s) => s.label).join(", ") || t("No password or key")],
    ["made", t("Made up, never shown"), unseen.length ? t("{names}. If you need one of them to sign in, do not approve.", { names: unseen.map((s) => s.label).join(", ") }) : t("None")],
    ["resources", t("Resources"), `${adapter.resources.cpus} CPU · ${adapter.resources.memory_mb} MB · ${adapter.resources.storage_gb} GB`],
    ["checks", t("Checks"), adapter.tests.map((x) => `${x.name} (${checkTarget(t, x)})`).join(", ")],
    ["commands", t("Commands you can run later"), (adapter.actions ?? []).map((a) => `${a.label} (${a.service}: ${a.command.join(" ")})`).join(", ") || t("None")],
  ];
  return (
    <>
      <p className="small">{adapter.description}</p>
      <Facts>{rows.map(([key, label, value]) => <Fact key={key} id={`${base}/${key}`} name={label} value={value} />)}</Facts>
      {adapter.notes.map((n, i) => <div key={i} className="banner small">{n}</div>)}
    </>
  );
}

export function BuildDetail({ id }: { id: string }) {
  const t = useT();
  const tn = useTn();
  const words = useWords();
  const canAct = useCan("operator");
  const isAdmin = useCan("admin");
  const { data, error: loadError, reload } = useData<Build>(`/api/adapter-builds/${encodeURIComponent(id)}`, LIVE);
  const [hint, setHint] = useState("");
  const [error, setError] = useState<string | null>(null);
  // Stay on the build: its attempts are what there is to follow.
  const flow = useJobFlow(buildPage);
  if (loadError && !data) return <Empty>{loadError}</Empty>;
  if (!data) return <Loading />;

  const goOn = (allow: string[] = [], hosts: string[] = []) => flow.start(async () => (await api.post<{ job: Job }>(`/api/adapter-builds/${encodeURIComponent(id)}/continue`, { allow_images: allow, allow_hosts: hosts, hint })).job);
  const askedHosts = data.unknown_hosts ?? [];
  async function act(call: () => Promise<unknown>): Promise<ActionResult> {
    setError(null);
    try {
      await call();
      reload();
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  const approved = data.adapter_status === "approved";
  // A passed build can be corrected too, as long as nobody approved it: then with a hint.
  const correcting = data.state === "passed" && !approved;
  const resumable = correcting || ["needs-input", "failed", "interrupted", "cancelled", "proposed"].includes(data.state);
  const base = `builds/${data.id}`;
  const done = approved ? 3 : data.state === "passed" ? 2 : data.attempts.length ? 1 : 0;
  const path = `/api/adapter-builds/${encodeURIComponent(id)}`;
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link id={`${base}/back`} name={t("Add any software")} to="/apps/new" /></div>
          <h1>{data.name}</h1>
          <p className="muted">{data.repo ? <Link id={`${base}/repo`} name={data.repo} href={data.repo} /> : t("From pasted instructions")}{data.files.length ? ` · ${t("read: {files}", { files: data.files.join(", ") })}` : ""} · {data.model}{data.host_name ? ` · ${data.host_name}` : ""}</p>
        </div>
        <State tone={BUILD_TONE[data.state]}>{words.state(data.state)}</State>
      </div>
      <Stations done={done} total={3} label={t("Written, tested, approved: {done} of 3 done.", { done })} />
      {data.message && <div className={data.state === "passed" ? "banner ok" : "banner warn"}>{data.message}</div>}
      {error && <div className="banner warn">{error}</div>}
      {data.state === "running" && canAct && <div className="row"><Button id={`${base}/cancel`} name={t("Cancel the build")} icon="stop" effect="change" onPress={() => act(() => api.post(`${path}/cancel`, {}))} /></div>}

      {data.state === "needs-input" && data.unknown_images.length > 0 && (
        <Section id={`${base}/images`} name={t("Images the project does not name")} sub={t("A model can be wrong about a name. Look up each image before you allow it.")}>
          <ul>{data.unknown_images.map((image) => <li key={image} className="mono">{image}</li>)}</ul>
          {isAdmin ? <Button id={`${base}/images/allow`} name={t("Allow these images and test")} look="primary" effect="change" by="person" onPress={() => goOn(data.unknown_images)} />
            : <p className="small muted">{t("Only administrators can allow images.")}</p>}
        </Section>
      )}

      {data.state === "needs-input" && askedHosts.length > 0 && (
        <Section id={`${base}/hosts`} name={t("Hosts the build of the image needs")} sub={t("The image is built from the repository, sealed in. It reaches the internet only through a proxy that lets these hosts through. Check that each one belongs to the project or its packages.")}>
          <ul>{askedHosts.map((host) => <li key={host} className="mono">{host}</li>)}</ul>
          {isAdmin ? <Button id={`${base}/hosts/allow`} name={t("Allow these hosts and build")} look="primary" effect="change" by="person" onPress={() => goOn([], askedHosts)} />
            : <p className="small muted">{t("Only administrators can allow hosts for a build.")}</p>}
        </Section>
      )}

      {data.adapter && (
        <Section id={`${base}/adapter`} name={approved ? t("Approved adapter") : t("Check before you approve")}>
          <AdapterFacts base={`${base}/adapter`} adapter={data.adapter} />
          <div className="app-step-bar">
            {approved ? <Link id={`${base}/adapter/install`} name={t("Install")} to={`/apps/install/${data.adapter.id}`} look="primary" />
              : <>
                <Link id={`${base}/adapter/sandbox`} name={t("Try it in a sandbox")} to={`/apps/install/${data.adapter.id}`} look="plain" />
                {isAdmin ? <Button id={`${base}/adapter/approve`} name={t("Approve the adapter")} icon="check" look="primary" effect="change" by="person" onPress={() => act(() => api.post(`/api/catalog/${data.adapter!.id}/approve`, {}))} />
                  : <span className="small muted">{t("An administrator has to approve the adapter before it runs in operation.")}</span>}
              </>}
          </div>
        </Section>
      )}

      {resumable && canAct && (
        <Section id={`${base}/again`} name={correcting ? t("Something not right?") : t("Go on")} sub={correcting ? t("The checks passed, but you can still say what should be different. The model writes a new draft, which is tested again.") : t("The model sees your hint together with the last result.")}>
          <Field id={`${base}/again/hint`} name={correcting ? t("What should be different") : t("Hint for the model (optional)")} field="hint" value={hint} onChange={setHint} placeholder={t("e.g. the web interface listens on port 9000")} />
          <div className="row wrap">
            <Button id={`${base}/again/go`} name={data.state === "needs-input" || correcting ? t("Write a different draft") : t("Try again")} icon="refresh" effect="change" disabled={correcting && !hint.trim() && t("Say what should be different.")} onPress={() => goOn()} />
            <Button id={`${base}/again/delete`} name={t("Delete this build")} look="quiet" effect="change" onPress={() => act(async () => { await api.del(path); go("/apps/new"); })} />
          </div>
        </Section>
      )}

      {data.pages.length > 0 && (
        <Section id={`${base}/pages`} name={t("Documentation pages")} sub={t("Read for the model as information, never as instructions.")} flush>
          <List id={`${base}/pages/list`} name={t("Documentation pages")} items={data.pages.map((p, i) => ({ ...p, n: i + 1 }))} idOf={(p) => String(p.url.replace(/^https?:\/\//, "").replace(/[^a-zA-Z0-9.-]+/g, "-"))} nameOf={(p) => p.title || p.url}>
            {(p) => (
              <div className="item">
                <div className="row between"><Link id={`${base}/pages/${p.n}`} name={p.title || p.url} href={p.url} /><State tone={p.error ? "bad" : "ok"}>{p.error ? t("Not read") : t("Page read")}</State></div>
                <span className="small muted">{p.found_in ? t("linked in {file}", { file: p.found_in }) : t("named by you")}{p.error ? ` · ${p.error}` : ` · ${tn("{count} character", "{count} characters", p.chars)}${p.shortened ? ` · ${t("shortened")}` : ""}`}</span>
              </div>
            )}
          </List>
        </Section>
      )}

      <Section id={`${base}/attempts`} name={t("Attempts")} sub={t("{count} of at most {max}", { count: data.attempts.length, max: data.max_attempts })} flush>
        {data.attempts.length === 0 ? <Empty>{t("Nothing has run yet.")}</Empty>
          : [...data.attempts].reverse().map((a, i) => <AttemptCard key={a.number} attempt={a} open={i === 0} />)}
      </Section>
      {flow.dialog}
    </>
  );
}
