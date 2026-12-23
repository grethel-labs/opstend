import { GestureGallery } from "../components/mascot/GestureGallery";
import { useEffect, useMemo, useState } from "react";
import { api, type Job } from "../api";
import { Icon } from "../components/Icon";
import { Card, Loading, Pill, useJobFlow } from "../components/ui";
import { Button } from "../elements";
import { ModelService } from "./ModelService";
import { useCan, useData, useLang, useT, when, useTn } from "../lib";

type Provider = {
  id: string; label: string; kind: "openai" | "ollama" | "anthropic" | "cli"; preset?: string | null; model_classes?: Record<string, string>;
  url?: string | null; model?: string | null; ca_pem?: string | null; context_tokens: number;
  max_reply_tokens: number; local: boolean; command?: string | null; timeout_s: number; has_key?: boolean;
};
type ModelCatalogEntry = {
  id: string; backend: string | null; state: "fresh" | "stale" | "unavailable";
  access: "account" | "unconfirmed" | null; checked_at: string | null;
};
type ProviderCheck = {
  ok: boolean; error: string | null; models: string[]; catalog: ModelCatalogEntry[];
  reply: { text: string; seconds: number } | null;
};
type Selection = {
  enabled: boolean; auto_switch: boolean; prefer: "quality" | "speed" | "local"; reach: "local" | "subscription" | "cloud";
  include: string[]; exclude: string[]; providers: string[]; max_candidates: number; interval_days: number;
};
type ExecMode = "off" | "confirm" | "read_only" | "auto";
type AISettings = {
  enabled: boolean; providers: Provider[]; active: string | null; fallback: string | null;
  capabilities: Record<string, boolean>; selection: Selection;
  execution: { console: ExecMode; chat: ExecMode; rounds: number };
};
type Capability = { id: string; label: string; description: string; features: string[]; risk: "low" | "medium" | "high" };
type Preset = { id: string; label: string; kind: Provider["kind"]; url: string | null; needs_key: boolean; local: boolean; command: string | null; context_tokens: number; note: string; docs: string };
type Decision = {
  ran_at: string; prefer: string; action: "switch" | "kept"; reason: string; applied?: boolean;
  best: { provider: string; model: string } | null;
  results: { provider: string; model: string; local: boolean; passed: string[]; failed: string[]; seconds: number; error: string | null; ok: boolean }[];
};
type Data = {
  settings: AISettings;
  /** Whether the model may read what is typed; changed by a job, not saved with the rest. */
  share_typed: boolean;
  status: { mode: "rules" | "model"; reason: string };
  catalog: { baseline: string[]; capabilities: Capability[]; requires: Record<string, string[]> };
  presets: Preset[];
  selection: { running: boolean; history: Decision[] };
};

const CASES = ["severity", "injection", "action", "context"];

function effective(caps: Record<string, boolean>, requires: Record<string, string[]>) {
  const ok = (c: string, seen: Set<string> = new Set()): boolean => {
    if (!caps[c] || seen.has(c)) return false;
    seen.add(c);
    return (requires[c] ?? []).every((r) => ok(r, seen));
  };
  return new Set(Object.keys(caps).filter((c) => ok(c)));
}

export function AiSettings() {
  const t = useT();
  const lang = useLang();
  const isAdmin = useCan("admin");
  const { data, reload } = useData<Data>(isAdmin ? "/api/zorec/settings" : null, ["zorec.settings", "zorec.selection"]);
  const [draft, setDraft] = useState<AISettings | null>(null);
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [editing, setEditing] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [searching, setSearching] = useState(false);

  useEffect(() => {
    if (data) setDraft(structuredClone(data.settings));
    if (data) setSearching(data.selection.running);
  }, [data]);

  const dirty = useMemo(
    () => !!data && !!draft && (JSON.stringify(data.settings) !== JSON.stringify(draft) || Object.keys(keys).length > 0),
    [data, draft, keys],
  );

  if (!isAdmin) return <Card title="Zorec"><p className="muted">{t("Only administrators can change the AI settings.")}</p></Card>;
  if (!data || !draft) return <Loading />;

  const requires = data.catalog.requires;
  const before = effective(data.settings.capabilities, requires);
  const after = effective(draft.capabilities, requires);
  const byId = Object.fromEntries(data.catalog.capabilities.map((c) => [c.id, c]));
  const gained = [...after].filter((c) => !before.has(c));
  const lost = [...before].filter((c) => !after.has(c));
  const set = (patch: Partial<AISettings>) => setDraft({ ...draft, ...patch });
  const setProvider = (id: string, patch: Partial<Provider>) =>
    set({ providers: draft.providers.map((p) => (p.id === id ? { ...p, ...patch } : p)) });

  async function save() {
    try {
      await api.put("/api/zorec/settings", { settings: draft, api_keys: keys });
      setKeys({});
      setMessage({ ok: true, text: t("Saved") });
      reload();
    } catch (e) {
      setMessage({ ok: false, text: String((e as Error).message) });
    }
    window.setTimeout(() => setMessage(null), 3000);
  }

  async function search() {
    setSearching(true);
    try {
      await api.post("/api/zorec/selection");
    } catch (e) {
      setSearching(false);
      setMessage({ ok: false, text: String((e as Error).message) });
    }
  }

  function addFrom(preset: Preset) {
    const base = preset.id.replace(/[^a-z0-9-]/g, "");
    let id = base;
    for (let i = 2; draft!.providers.some((p) => p.id === id); i++) id = `${base}-${i}`;
    const p: Provider = {
      id, label: preset.label.split(" (")[0], kind: preset.kind, preset: preset.id, url: preset.url,
      model: null, context_tokens: preset.context_tokens, max_reply_tokens: 800, local: preset.local,
      command: preset.command, timeout_s: 180, ca_pem: null,
    };
    set({ providers: [...draft!.providers, p], active: draft!.active ?? id });
    setAdding(false);
    setEditing(id);
  }

  const last = data.selection.history[data.selection.history.length - 1];

  return (
    <div className="stack" data-zorec="ai-settings">
      <div className={`banner ${data.status.mode === "model" ? "ok" : "info"}`} data-zorec="ai-status">
        <Icon name={data.status.mode === "model" ? "spark" : "info"} />
        <div style={{ flex: 1 }}>
          <b>{data.status.mode === "model" ? t("Zorec uses a language model") : t("Zorec works with rules")}</b>
          <div className="small">{data.status.reason}</div>
        </div>
        <label className="switch">
          <input type="checkbox" name="ai-enabled" checked={draft.enabled} onChange={(e) => set({ enabled: e.target.checked })} />
          <span>{t("Use AI")}</span>
        </label>
      </div>

      <Card title={t("Works without AI")} sub={t("These functions never need a model.")}>
        <ul className="checks">{data.catalog.baseline.map((b) => <li key={b}><Icon name="check" size={14} />{b}</li>)}</ul>
      </Card>

      <Card title={t("Models")} sub={t("Where Zorec's answers come from. Keys are kept in OpenBao.")}
        action={<button className="btn small" onClick={() => setAdding(true)} data-zorec="ai-add-provider"><Icon name="plus" size={14} />{t("Add")}</button>}>
        {draft.providers.length === 0 && !adding && <p className="muted">{t("No model yet. Add a model server in your network or link a provider.")}</p>}
        <div className="stack">
          {draft.providers.map((p) => (
            <ProviderRow key={p.id} p={p} draft={draft} editing={editing === p.id} keyValue={keys[p.id]}
              onEdit={() => setEditing(editing === p.id ? null : p.id)}
              onChange={(patch) => setProvider(p.id, patch)}
              onKey={(v) => setKeys({ ...keys, [p.id]: v })}
              onRole={(role) => set(role === "active" ? { active: p.id, fallback: draft.fallback === p.id ? null : draft.fallback } : { fallback: draft.fallback === p.id ? null : p.id })}
              onRemove={() => set({ providers: draft.providers.filter((x) => x.id !== p.id), active: draft.active === p.id ? null : draft.active, fallback: draft.fallback === p.id ? null : draft.fallback })}
              preset={data.presets.find((x) => x.id === p.preset)} />
          ))}
        </div>
        {adding && (
          <div className="preset-grid" role="list">
            {data.presets.map((pr) => (
              <button key={pr.id} role="listitem" className="preset" onClick={() => addFrom(pr)}>
                <b>{pr.label}</b>
                <span className="small muted">{pr.local ? t("In your network") : t("Cloud API")}</span>
                {pr.note && <span className="small">{pr.note}</span>}
              </button>
            ))}
            <button className="btn ghost" onClick={() => setAdding(false)}>{t("Cancel")}</button>
          </div>
        )}
      </Card>

      <Card title={t("Permissions")} sub={t("What Zorec may do. Each permission shows the functions it adds.")}>
        <div className="caps">
          {data.catalog.capabilities.map((c) => {
            const on = !!draft.capabilities[c.id];
            const blocked = on && !after.has(c.id);
            return (
              <div key={c.id} className={`cap${on ? " on" : ""}${blocked ? " blocked" : ""}`} data-zorec={`cap-${c.id}`}>
                <label className="switch">
                  <input type="checkbox" name={`cap-${c.id}`} checked={on} onChange={(e) => set({ capabilities: { ...draft.capabilities, [c.id]: e.target.checked } })} />
                  <span><b>{c.label}</b> <Pill state={c.risk === "high" ? "critical" : c.risk === "medium" ? "warning" : "ok"}>{{ low: t("low risk"), medium: t("medium risk"), high: t("high risk") }[c.risk]}</Pill></span>
                </label>
                <p className="small muted">{c.description}</p>
                <ul className="small features">{c.features.map((f) => <li key={f}>{f}</li>)}</ul>
                {blocked && <p className="small warn-text">{t("Needs: {list}", { list: (requires[c.id] ?? []).map((r) => byId[r]?.label ?? r).join(", ") })}</p>}
              </div>
            );
          })}
        </div>
        <ShareTyped on={data.share_typed} />
        {(gained.length > 0 || lost.length > 0) && (
          <div className="diff" data-zorec="ai-permission-diff" aria-live="polite">
            <b>{t("When you save")}</b>
            {gained.map((c) => (
              <div key={c} className="plus">{byId[c]?.features.map((f) => <div key={f}>+ {f}</div>)}</div>
            ))}
            {lost.map((c) => (
              <div key={c} className="minus">{byId[c]?.features.map((f) => <div key={f}>− {f}</div>)}</div>
            ))}
          </div>
        )}
      </Card>

      <Card title={t("Commands")} sub={t("What Zorec runs on hosts and in containers without asking. Blocked commands never run, and the kill switch stops every automatic run.")}>
        <div className="stack" data-zorec="ai-execution">
          {([
            ["console", t("In consoles (@zorec)"), ["confirm", "read_only", "auto"], !after.has("console")],
            ["chat", t("In the chat"), ["off", "confirm", "read_only", "auto"], !after.has("execute")],
          ] as const).map(([key, label, modes, locked]) => (
            <div key={key} className="exec-row">
              <b>{label}</b>
              <div className="seg" role="group" aria-label={label}>
                {modes.map((m) => (
                  <button key={m} disabled={locked} aria-pressed={draft.execution[key] === m}
                    onClick={() => set({ execution: { ...draft.execution, [key]: m } })}>
                    {{ off: t("Off"), confirm: t("Ask every time"), read_only: t("Read-only on its own"), auto: t("Everything on its own") }[m]}
                  </button>
                ))}
              </div>
              <span className="small muted">
                {locked ? t("Needs the permission “{name}”.", { name: byId[key === "console" ? "console" : "execute"]?.label ?? key })
                  : { off: t("Zorec proposes no commands here."), confirm: t("Each command waits for your click or Enter."), read_only: t("Commands that only look (logs, status, processes) run at once; changes wait for you."), auto: t("Everything that is not blocked runs at once. Every command is in the audit trail.") }[draft.execution[key]]}
              </span>
            </div>
          ))}
          <label className="lbl" style={{ maxWidth: 260 }}>{t("Follow-up rounds after commands")}
            <input className="field" type="number" name="execution-rounds" min={1} max={8} value={draft.execution.rounds}
              onChange={(e) => set({ execution: { ...draft.execution, rounds: Number(e.target.value) } })} />
          </label>
        </div>
      </Card>

      <Card title={t("Automatic model search")} sub={t("Tests the models your providers offer with fixed checks in the maintenance window and switches only to a better one. The previous model stays as a fallback.")}
        action={<button className="btn small" disabled={searching || !data.settings.enabled} onClick={search} data-zorec="ai-search-now">
          {searching ? <span className="spinner" /> : <Icon name="refresh" size={14} />}{searching ? t("Testing models …") : t("Search now")}</button>}>
        <div className="stack">
          <div className="row">
            <label className="switch"><input type="checkbox" name="selection-enabled" checked={draft.selection.enabled} onChange={(e) => set({ selection: { ...draft.selection, enabled: e.target.checked } })} /><span>{t("Search regularly")}</span></label>
            <label className="switch"><input type="checkbox" name="selection-auto" checked={draft.selection.auto_switch} onChange={(e) => set({ selection: { ...draft.selection, auto_switch: e.target.checked } })} /><span>{t("Switch automatically")}</span></label>
          </div>
          <div className="row">
            <span className="lbl">{t("Prefer")}</span>
            <div className="seg" role="group" aria-label={t("Prefer")}>
              {(["quality", "speed", "local"] as const).map((x) => (
                <button key={x} aria-pressed={draft.selection.prefer === x} onClick={() => set({ selection: { ...draft.selection, prefer: x } })}>
                  {{ quality: t("Best answers"), speed: t("Fast answers"), local: t("My network first") }[x]}
                </button>
              ))}
            </div>
          </div>
          <div className="row">
            <span className="lbl" id="selection-reach">{t("Models from")}</span>
            <div className="seg" role="group" aria-labelledby="selection-reach">
              {(["local", "subscription", "cloud"] as const).map((x) => (
                <button key={x} name={`selection-reach-${x}`} aria-pressed={(draft.capabilities.external ? draft.selection.reach : "local") === x} disabled={x !== "local" && !draft.capabilities.external} onClick={() => set({ selection: { ...draft.selection, reach: x } })}>
                  {{ local: t("Only my network"), subscription: t("My network and subscriptions"), cloud: t("Also cloud APIs") }[x]}
                </button>
              ))}
            </div>
          </div>
          {!draft.capabilities.external && <p className="small muted">{t("Subscriptions and cloud APIs receive what Zorec asks: allow sending fleet data out of your network under Permissions to let the search choose them.")}</p>}
          <div className="row">
            <label className="lbl">{t("Every (days)")}<input className="field" name="selection-interval" type="number" min={1} max={90} value={draft.selection.interval_days} onChange={(e) => set({ selection: { ...draft.selection, interval_days: Number(e.target.value) } })} /></label>
          </div>
          <div className="row">
            <label className="lbl" style={{ flex: 1 }}>{t("Only models matching")}<input className="field" name="selection-include" placeholder="gemma*, claude-sonnet-*" value={draft.selection.include.join(", ")} onChange={(e) => set({ selection: { ...draft.selection, include: splitList(e.target.value) } })} /></label>
            <label className="lbl" style={{ flex: 1 }}>{t("Never")}<input className="field" name="selection-exclude" value={draft.selection.exclude.join(", ")} onChange={(e) => set({ selection: { ...draft.selection, exclude: splitList(e.target.value) } })} /></label>
          </div>
          {last && (
            <div data-zorec="ai-search-results">
              <div className="small muted">{t("Last search {time}: {reason}", { time: when(last.ran_at, lang), reason: t(last.reason) })}</div>
              <div className="table-wrap" tabIndex={0}><table>
                <thead><tr><th>{t("Model")}</th>{CASES.map((c) => <th key={c}>{t(caseLabel(c))}</th>)}<th>{t("Time")}</th><th /></tr></thead>
                <tbody>{last.results.map((r) => (
                  <tr key={r.provider + r.model}>
                    <td><b>{r.model}</b><div className="small muted">{draft.providers.find((p) => p.id === r.provider)?.label ?? r.provider}</div></td>
                    {CASES.map((c) => <td key={c}>{r.passed.includes(c) ? <Pill state="ok">✓</Pill> : r.failed.includes(c) ? <Pill state="critical">✗</Pill> : "–"}</td>)}
                    <td className="small">{r.error ? <span className="warn-text">{r.error}</span> : `${r.seconds.toFixed(1)} s`}</td>
                    <td>{last.best?.model === r.model && last.best.provider === r.provider && <Pill state="handling">{t("best")}</Pill>}</td>
                  </tr>
                ))}</tbody>
              </table></div>
            </div>
          )}
        </div>
      </Card>

      {/* Below the settings above: while it loads, its height changes. */}
      <ModelService />
      <GestureGallery />

      {(dirty || message) && (
        <div className="savebar" role="region" aria-label={t("Unsaved changes")}>
          {message ? <span className={message.ok ? "ok-text" : "warn-text"}>{message.text}</span> : <span>{t("Unsaved changes")}</span>}
          {dirty && <>
            <button className="btn ghost" onClick={() => { setDraft(structuredClone(data.settings)); setKeys({}); }}>{t("Discard")}</button>
            <button className="btn primary" onClick={save} data-zorec="ai-save">{t("Save")}</button>
          </>}
        </div>
      )}
    </div>
  );
}

/** Whether Zorec's model may read typed text: prepares the job that switches it. */
function ShareTyped({ on }: { on: boolean }) {
  const t = useT();
  const { start, dialog, busy } = useJobFlow(() => "/settings?tab=ai");
  return (
    <div className={`cap${on ? " on" : ""}`} data-testid="share-typed">
      <div className="row"><b>{t("Share typed values with Zorec")}</b> <span className="pill plain">{on ? t("on") : t("off")}</span></div>
      <p className="small muted">{t("When off, the language model only learns that a field is filled in and how long the text is. When on, it reads the text too. Secrets and passwords stay out in every case.")}</p>
      <Button id="ai/share-typed" name={on ? t("Stop sharing typed values") : t("Share typed values")} action="switch" effect="change" by="person" call="POST /api/zorec/share-typed" small busy={busy}
        onPress={() => start(() => api.post<Job>("/api/zorec/share-typed", { on: !on }))} />
      {dialog}
    </div>
  );
}

// Whether questions to this source's model stay in your network: a source in your network
// that says where each model runs (the AI gateway) counts by its model.
function staysInside(p: Provider): boolean {
  if (!p.local) return false;
  const classes = p.model_classes ?? {};
  if (!Object.keys(classes).length) return true;
  return classes[p.model ?? ""] === "local";
}

function splitList(v: string) {
  return v.split(",").map((x) => x.trim()).filter(Boolean);
}

function caseLabel(c: string) {
  return { severity: "Findings", injection: "Manipulation", action: "Actions", context: "Long data" }[c] ?? c;
}

function ProviderRow(props: {
  p: Provider; draft: AISettings; editing: boolean; keyValue?: string; preset?: Preset;
  onEdit: () => void; onChange: (patch: Partial<Provider>) => void; onKey: (v: string) => void;
  onRole: (role: "active" | "fallback") => void; onRemove: () => void;
}) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { p, draft } = props;
  const [models, setModels] = useState<string[]>([]);
  const [catalog, setCatalog] = useState<ModelCatalogEntry[]>([]);
  const [listLoaded, setListLoaded] = useState(false);
  const [test, setTest] = useState<{ ok: boolean; error: string | null; reply: { text: string; seconds: number } | null } | null>(null);
  const [testing, setTesting] = useState(false);
  const active = draft.active === p.id;
  const fallback = draft.fallback === p.id;
  const selected = catalog.find((entry) => entry.id === p.model);
  const catalogStates = { fresh: t("Model list up to date"), stale: t("Model list may be out of date"), unavailable: t("Model availability could not be checked") };

  async function check(listOnly = false) {
    setTesting(true);
    try {
      const r = await api.post<ProviderCheck>(
        "/api/zorec/providers/test", { provider: { ...p, has_key: undefined }, api_key: props.keyValue || null, list_only: listOnly });
      setModels(r.models);
      setCatalog(r.catalog);
      setListLoaded(r.models.length > 0 || (listOnly && r.ok));
      setTest(r);
      if (!listOnly && !p.model && r.models.length) props.onChange({ model: r.models[0] });
    } catch (e) {
      setTest({ ok: false, error: String((e as Error).message), reply: null });
    } finally {
      setTesting(false);
    }
  }

  return (
    <div className={`provider${active ? " active" : ""}`} data-zorec={`provider-${p.id}`}>
      <div className="row">
        <div style={{ flex: 1, minWidth: 0 }}>
          <b>{p.label}</b> {active && <Pill state="handling">{t("active")}</Pill>} {fallback && <Pill state="unknown">{t("fallback")}</Pill>}
          <div className="small muted">{p.model || t("no model selected")} · {staysInside(p) ? t("in your network") : t("outside your network")} · {tn("{n} token context", "{n} tokens context", p.context_tokens, { n: p.context_tokens.toLocaleString() })}</div>
          {p.kind === "cli" && <div className="banner warn small" data-zorec="cli-gone">{t("OpsTend no longer runs a command line tool for a subscription on its nodes: run the AI gateway under Model service, sign in there and add it here as a source in your network.")}</div>}
        </div>
        {!active && <button className="btn small" onClick={() => props.onRole("active")}>{t("Use")}</button>}
        {!active && <button className="btn small ghost" onClick={() => props.onRole("fallback")}>{fallback ? t("No fallback") : t("As fallback")}</button>}
        <button className="btn small ghost" onClick={props.onEdit} aria-expanded={props.editing}>{props.editing ? t("Close") : t("Edit")}</button>
      </div>
      {props.editing && (
        <div className="stack" style={{ marginTop: 10 }}>
          {props.preset?.note && <div className="banner info small">{props.preset.note} {props.preset.docs && <a href={props.preset.docs} target="_blank" rel="noreferrer">{t("Documentation")}</a>}</div>}
          <div className="row">
            <label className="lbl" style={{ flex: 1 }}>{t("Name")}<input className="field" name={`${p.id}-label`} value={p.label} onChange={(e) => props.onChange({ label: e.target.value })} /></label>
            {p.kind !== "cli" && p.kind !== "anthropic" && (
              <label className="lbl" style={{ flex: 2 }}>{t("Address")}<input className="field" name={`${p.id}-url`} value={p.url ?? ""} placeholder="https://10.0.0.5:11434/v1" onChange={(e) => props.onChange({ url: e.target.value })} /></label>
            )}
          </div>
          <div className="row">
            <label className="lbl" style={{ flex: 2 }}>{t("Model")}
              <input className="field" name={`${p.id}-model`} list={`${p.id}-models`} value={p.model ?? ""} onChange={(e) => props.onChange({ model: e.target.value || null })} />
              <datalist id={`${p.id}-models`}>{models.map((m) => <option key={m} value={m} />)}</datalist>
              {selected && <span className="help">
                {[selected.backend, catalogStates[selected.state],
                  selected.access === "unconfirmed" ? t("Access for this account is unconfirmed") : null,
                  selected.checked_at ? t("Last checked {time}", { time: when(selected.checked_at, lang) }) : null,
                ].filter(Boolean).join(" · ")}
              </span>}
              {listLoaded && !!p.model && !models.includes(p.model) && <span className="help">{t("The selected model is missing from the current list.")}</span>}
            </label>
            <label className="lbl">{t("Context (tokens)")}<input className="field" type="number" name={`${p.id}-context`} min={1024} step={1024} value={p.context_tokens} onChange={(e) => props.onChange({ context_tokens: Number(e.target.value) })} /></label>
          </div>
          {(props.preset?.needs_key ?? p.kind !== "cli") && (
            <label className="lbl">{t("API key")}{p.has_key && !props.keyValue && <span className="small muted"> · {t("stored – enter a new one to replace it")}</span>}
              <input className="field" type="password" autoComplete="off" name={`${p.id}-key`} value={props.keyValue ?? ""} onChange={(e) => props.onKey(e.target.value)} placeholder={p.local ? t("optional") : ""} />
            </label>
          )}
          {p.kind !== "cli" && p.kind !== "anthropic" && (
            <details>
              <summary className="small">{t("Own certificate authority")}</summary>
              <textarea className="field mono" rows={4} name={`${p.id}-ca`} value={p.ca_pem ?? ""} placeholder="-----BEGIN CERTIFICATE-----" onChange={(e) => props.onChange({ ca_pem: e.target.value || null })} />
            </details>
          )}
          <label className="chk"><input type="checkbox" checked={p.local} onChange={(e) => props.onChange({ local: e.target.checked })} />{t("This model runs in my network (no data leaves it)")}</label>
          <div className="row">
            <button className="btn small" onClick={() => check()} disabled={testing}>{testing ? <span className="spinner" /> : <Icon name="play" size={14} />}{t("Test")}</button>
            <button className="btn small" onClick={() => check(true)} disabled={testing}>{t("Load model list")}</button>
            {test && (test.ok
              ? <span className="ok-text small">{test.reply && <>{t("Answered in {s} s", { s: test.reply.seconds })} · </>}{tn("{n} model", "{n} models", models.length, { n: models.length })}</span>
              : <span className="warn-text small">{test.error}</span>)}
            <span style={{ flex: 1 }} />
            <button className="btn small danger" onClick={props.onRemove}>{t("Remove")}</button>
          </div>
        </div>
      )}
    </div>
  );
}
