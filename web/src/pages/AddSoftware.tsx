import { useState } from "react";
import { api, type Job } from "../api";
import { Icon } from "../components/Icon";
import { Card, Empty, Loading, Pill, useJobFlow } from "../components/ui";
import { go, href, useCan, useData, useLang, useRoute, useT, when, useTn } from "../lib";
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

const BUILD_PILL: Record<BuildState, string> = { proposed: "previewed", running: "verifying", "needs-input": "scheduled", passed: "ok", failed: "failed", cancelled: "stopped", interrupted: "unknown" };
const ATTEMPT_PILL: Record<Attempt["verdict"], string> = { writing: "verifying", testing: "verifying", invalid: "failed", "needs-input": "scheduled", failed: "failed", passed: "ok" };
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

  async function run(kind: "ai" | "rules", action: () => Promise<void>) {
    setBusy(kind);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(String((e as Error).message));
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
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href("/apps")}>{t("Applications")}</a></div>
          <h1>{t("Add any software")}</h1>
          <p className="muted">{t("A model reads the project and writes an adapter. OpsTend tries it in a sealed sandbox, and the model improves it until the checks pass. You approve the result.")}</p>
        </div>
        {canAct && <a className="btn" href={href("/apps/write")} data-zorec="write-adapter"><Icon name="link" />{t("Write the adapter yourself")}</a>}
      </div>
      {canAct && (
        <Card>
          <form className="grid" onSubmit={(e) => { e.preventDefault(); if (ready) build(); }}>
            <label className="lbl">{t("Public repository on GitHub, GitLab.com, or Codeberg")}
              <div className="row">
                <input name="repo" className="field" style={{ flex: 1, minWidth: 240 }} value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="https://github.com/owner/repo" />
                <button type="button" className="btn ghost" onClick={() => setRepo("https://github.com/workshop/weather-station")}>{t("Load example")}</button>
              </div>
            </label>
            <details>
              <summary>{t("No repository, or something to add? Paste the installation instructions")}</summary>
              <div className="grid" style={{ marginTop: 8 }}>
                <textarea name="notes" className="field" rows={6} value={notes} onChange={(e) => setNotes(e.target.value)} aria-label={t("Installation instructions")} placeholder={"docker run -p 8080:80 -v data:/data example/app:2"} />
                <label className="lbl">{t("Name of the software")}<input name="software-name" className="field" value={name} onChange={(e) => setName(e.target.value)} /></label>
              </div>
            </details>
            <details>
              <summary>{t("Documentation on other web sites")}</summary>
              <div className="grid" style={{ marginTop: 8 }}>
                <div className="small muted">{t("OpsTend reads up to four pages, as text only, from public addresses. The model gets them as information, never as instructions; images that only a page names still need your approval.")}</div>
                <textarea name="pages" className="field" rows={3} value={pages} onChange={(e) => setPages(e.target.value)} aria-label={t("Addresses of documentation pages, one per line")} placeholder="https://docs.example.org/install" />
                <label className="row small"><input type="checkbox" name="readme-links" checked={readmeLinks} onChange={(e) => setReadmeLinks(e.target.checked)} />{t("Also read the installation pages the README links to")}</label>
              </div>
            </details>
            {data.model.available ? (
              <p className="small muted">{data.model.local
                ? t("Written by {model} in your own network.", { model: data.model.label })
                : t("Written by {model}. The project files and sandbox logs are sent to this provider.", { model: data.model.label })}</p>
            ) : (
              <div className="banner warn">{data.model.reason} <a href={href("/settings/ai")}>{t("AI settings")}</a></div>
            )}
            <div className="row">
              <button className="btn primary" disabled={!ready || busy !== null}><Icon name="plus" />{busy === "ai" ? t("Reading …") : t("Build the adapter with AI")}</button>
              <button type="button" className="btn" disabled={!repo || busy !== null} onClick={byRules}>{busy === "rules" ? t("Reading …") : t("Without AI: draft with fixed rules")}</button>
            </div>
          </form>
          {error && <div className="banner warn" style={{ marginTop: 12 }}>{error}</div>}
        </Card>
      )}
      {draft && (
        <Card title={t("Draft: {name}", { name: draft.adapter.name })} sub={draft.adapter.origin ?? ""}>
          <div className="stack">
            {draft.questions.map((q) => <div key={q} className="banner warn">{q}</div>)}
            {draft.adapter.notes.map((q) => <div key={q} className="banner">{q}</div>)}
            <p className="small">{t("Services")}: {draft.adapter.services.map((s) => s.name).join(", ")} · {t("Settings")}: {draft.adapter.settings.length}</p>
            {draft.adapter.build && <p className="small">{t("Built from source")}: <span className="mono">{sourceLine(draft.adapter.build)}</span> · {t("The build may reach")}: {draft.adapter.build.egress_hosts.join(", ") || t("Nothing")}</p>}
            <div><a className="btn primary" href={href(`/apps/install/${draft.adapter.id}`)}>{t("Test in a sandbox")}</a></div>
          </div>
        </Card>
      )}
      <Card title={t("Adapter builds")} flush>
        {data.builds.length === 0 ? <Empty>{t("No adapter has been built yet.")}</Empty> : data.builds.map((b) => (
          <a key={b.id} className="item" href={href(`/apps/builds/${b.id}`)} style={{ color: "inherit" }}>
            <div className="row between"><b>{b.name}</b><Pill state={BUILD_PILL[b.state]}>{words.state(b.state)}</Pill></div>
            <span className="small muted">{tn("{count} attempt", "{count} attempts", b.attempts)} · {when(b.updated_at, lang)}{b.adapter_status === "approved" ? ` · ${t("approved")}` : ""}</span>
          </a>
        ))}
      </Card>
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
      <summary className="row between"><b>{t("Attempt {number}", { number: attempt.number })}</b><Pill state={ATTEMPT_PILL[attempt.verdict]}>{words.verdict(attempt.verdict)}</Pill></summary>
      {attempt.summary && <p className="small"><span className="muted">{t("The model says:")}</span> {attempt.summary}</p>}
      {attempt.problems.length > 0 && <ul className="small">{attempt.problems.map((p, i) => <li key={i}>{p.text}</li>)}</ul>}
      {attempt.error && <div className="banner warn small">{attempt.error}</div>}
      {attempt.checks.map((c, i) => <div key={i} className="row between small"><span>{c.name}{c.detail ? <span className="muted"> · {c.detail}</span> : null}</span><Pill state={c.ok ? "ok" : "failed"}>{c.ok ? t("passed") : t("failed")}</Pill></div>)}
      {bad.map((c) => <div key={c.name} className="small muted">{c.name}: {t(c.status)}, {tn("exit code {code}, {count} restart", "exit code {code}, {count} restarts", c.restarts, { code: c.exit, count: c.restarts })}{c.oom ? ` · ${t("out of memory")}` : ""}</div>)}
      {Object.keys(attempt.logs).length > 0 && (
        <details><summary className="small">{t("Last log lines")}</summary>{Object.entries(attempt.logs).map(([service, text]) => <div key={service}><span className="small muted">{service}</span><pre className="cmdout">{text}</pre></div>)}</details>
      )}
      {attempt.adapter_yaml && <details><summary className="small">{t("This draft")}</summary><pre className="cmdout">{attempt.adapter_yaml}</pre></details>}
    </details>
  );
}

/** What an adapter would get, in plain words, before anyone approves it. */
function AdapterFacts({ adapter }: { adapter: Draft }) {
  const t = useT();
  const open = adapter.services.flatMap((s) => s.ports.filter((p) => p.exposure !== "internal").map((p) => `${s.name}:${p.container}`));
  const kept = adapter.services.flatMap((s) => s.volumes.filter((v) => v.backup).map((v) => v.path));
  const asked = adapter.settings.filter((s) => s.type === "secret" && s.required && !s.generate && !s.template);
  const unseen = adapter.settings.filter((s) => s.type === "secret" && s.generate);
  const rows: [string, string][] = [
    [t("Images that will run"), adapter.services.map((s) => s.image ?? t("{service}: built from source", { service: s.name })).join(", ")],
    ...(adapter.build ? [[t("Built from source"), sourceLine(adapter.build)], [t("The build may reach"), adapter.build.egress_hosts.join(", ") || t("Nothing")]] as [string, string][] : []),
    [t("Reachable in your network"), open.join(", ") || t("Nothing")],
    [t("Internet"), adapter.network.egress === "none" ? t("No internet") : adapter.network.egress_hosts.join(", ")],
    [t("Devices"), adapter.devices.map((d) => d.kind.toUpperCase()).join(", ") || t("None")],
    [t("Data to keep"), kept.join(", ") || t("None")],
    [t("You will be asked for"), asked.map((s) => s.label).join(", ") || t("No password or key")],
    [t("Made up, never shown"), unseen.length ? t("{names}. If you need one of them to sign in, do not approve.", { names: unseen.map((s) => s.label).join(", ") }) : t("None")],
    [t("Resources"), `${adapter.resources.cpus} CPU · ${adapter.resources.memory_mb} MB · ${adapter.resources.storage_gb} GB`],
    [t("Checks"), adapter.tests.map((x) => `${x.name} (${checkTarget(t, x)})`).join(", ")],
    [t("Commands you can run later"), (adapter.actions ?? []).map((a) => `${a.label} (${a.service}: ${a.command.join(" ")})`).join(", ") || t("None")],
  ];
  return (
    <>
      <p className="small">{adapter.description}</p>
      <div className="table-wrap" tabIndex={0}><table><tbody>{rows.map(([label, value]) => <tr key={label}><td className="muted">{label}</td><td style={{ overflowWrap: "anywhere" }}>{value}</td></tr>)}</tbody></table></div>
      {adapter.notes.map((n) => <div key={n} className="banner small" style={{ marginTop: 8 }}>{n}</div>)}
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
  if (loadError && !data) return <Card><Empty>{loadError}</Empty></Card>;
  if (!data) return <Loading />;

  const goOn = (allow: string[] = [], hosts: string[] = []) => flow.start(async () => (await api.post<{ job: Job }>(`/api/adapter-builds/${encodeURIComponent(id)}/continue`, { allow_images: allow, allow_hosts: hosts, hint })).job);
  const askedHosts = data.unknown_hosts ?? [];
  async function act(call: () => Promise<unknown>) {
    setError(null);
    try {
      await call();
      reload();
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  const approved = data.adapter_status === "approved";
  // A passed build can be corrected too, as long as nobody approved it: then with a hint.
  const correcting = data.state === "passed" && !approved;
  const resumable = correcting || ["needs-input", "failed", "interrupted", "cancelled", "proposed"].includes(data.state);
  return (
    <>
      <div className="page-head">
        <div>
          <div className="eyebrow"><a href={href("/apps/new")}>{t("Add any software")}</a></div>
          <h1>{data.name}</h1>
          <p className="muted">{data.repo ? <a href={data.repo} target="_blank" rel="noreferrer">{data.repo}</a> : t("From pasted instructions")}{data.files.length ? ` · ${t("read: {files}", { files: data.files.join(", ") })}` : ""} · {data.model}{data.host_name ? ` · ${data.host_name}` : ""}</p>
        </div>
        <Pill state={BUILD_PILL[data.state]}>{words.state(data.state)}</Pill>
      </div>
      {data.message && <div className={data.state === "passed" ? "banner ok" : "banner warn"}>{data.message}</div>}
      {error && <div className="banner warn">{error}</div>}
      {data.state === "running" && canAct && <div className="row"><button className="btn" onClick={() => act(() => api.post(`/api/adapter-builds/${encodeURIComponent(id)}/cancel`, {}))}><Icon name="stop" />{t("Cancel the build")}</button></div>}

      {data.pages.length > 0 && (
        <Card title={t("Documentation pages")} sub={t("Read for the model as information, never as instructions.")} flush>
          {data.pages.map((p) => (
            <div key={p.url} className="item">
              <div className="row between"><a href={p.url} target="_blank" rel="noreferrer" style={{ overflowWrap: "anywhere" }}>{p.title || p.url}</a><Pill state={p.error ? "failed" : "ok"}>{p.error ? t("Not read") : t("Page read")}</Pill></div>
              <span className="small muted">{p.found_in ? t("linked in {file}", { file: p.found_in }) : t("named by you")}{p.error ? ` · ${p.error}` : ` · ${tn("{count} character", "{count} characters", p.chars)}${p.shortened ? ` · ${t("shortened")}` : ""}`}</span>
            </div>
          ))}
        </Card>
      )}

      {data.adapter && (
        <Card title={approved ? t("Approved adapter") : t("Check before you approve")}>
          <AdapterFacts adapter={data.adapter} />
          <div className="row" style={{ marginTop: 12 }}>
            {approved ? <a className="btn primary" href={href(`/apps/install/${data.adapter.id}`)}>{t("Install")}</a>
              : <>
                {isAdmin ? <button className="btn primary" onClick={() => act(() => api.post(`/api/catalog/${data.adapter!.id}/approve`, {}))}><Icon name="check" />{t("Approve the adapter")}</button>
                  : <span className="small muted">{t("An administrator has to approve the adapter before it runs in operation.")}</span>}
                <a className="btn" href={href(`/apps/install/${data.adapter.id}`)}>{t("Try it in a sandbox")}</a>
              </>}
          </div>
        </Card>
      )}

      {data.state === "needs-input" && data.unknown_images.length > 0 && (
        <Card title={t("Images the project does not name")} sub={t("A model can be wrong about a name. Look up each image before you allow it.")}>
          <ul>{data.unknown_images.map((image) => <li key={image} className="mono">{image}</li>)}</ul>
          {isAdmin ? <button className="btn primary" onClick={() => goOn(data.unknown_images)}>{t("Allow these images and test")}</button>
            : <p className="small muted">{t("Only administrators can allow images.")}</p>}
        </Card>
      )}

      {data.state === "needs-input" && askedHosts.length > 0 && (
        <Card title={t("Hosts the build of the image needs")} sub={t("The image is built from the repository, sealed in. It reaches the internet only through a proxy that lets these hosts through. Check that each one belongs to the project or its packages.")}>
          <ul>{askedHosts.map((host) => <li key={host} className="mono">{host}</li>)}</ul>
          {isAdmin ? <button className="btn primary" onClick={() => goOn([], askedHosts)}>{t("Allow these hosts and build")}</button>
            : <p className="small muted">{t("Only administrators can allow hosts for a build.")}</p>}
        </Card>
      )}

      {resumable && canAct && (
        <Card title={correcting ? t("Something not right?") : t("Go on")} sub={correcting ? t("The checks passed, but you can still say what should be different. The model writes a new draft, which is tested again.") : t("The model sees your hint together with the last result.")}>
          <label className="lbl">{correcting ? t("What should be different") : t("Hint for the model (optional)")}
            <input name="hint" className="field" value={hint} onChange={(e) => setHint(e.target.value)} placeholder={t("e.g. the web interface listens on port 9000")} /></label>
          <div className="row" style={{ marginTop: 8 }}>
            <button className="btn" disabled={correcting && !hint.trim()} onClick={() => goOn()}><Icon name="refresh" />{data.state === "needs-input" || correcting ? t("Write a different draft") : t("Try again")}</button>
            <button className="btn ghost" onClick={() => act(async () => { await api.del(`/api/adapter-builds/${encodeURIComponent(id)}`); go("/apps/new"); })}>{t("Delete this build")}</button>
          </div>
        </Card>
      )}

      <Card title={t("Attempts")} sub={t("{count} of at most {max}", { count: data.attempts.length, max: data.max_attempts })} flush>
        {data.attempts.length === 0 ? <Empty>{t("Nothing has run yet.")}</Empty>
          : [...data.attempts].reverse().map((a, i) => <AttemptCard key={a.number} attempt={a} open={i === 0} />)}
      </Card>
      {flow.dialog}
    </>
  );
}
