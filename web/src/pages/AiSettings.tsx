import { GestureGallery } from "../components/mascot/GestureGallery";
import { Icon } from "../components/Icon";
import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { Loading } from "../components/Loading";
import { useJobFlow } from "../components/jobFlow";
import { Button, Choice, Field, Link, List, Section, Setting, State, Switch, Table, Text, type ActionResult, type Option } from "../elements";
import { ModelService } from "./ModelService";
import { useCan, useData, useLang, useT, when, useTn } from "../lib";
import { Band } from "./settings/Band";
import { Described } from "./settings/Described";
import { useDraft, useSettings, type Entry } from "./settings/draft";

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
  const isAdmin = useCan("admin");
  if (!isAdmin) return <Section id="ai" name="Zorec"><Text id="ai/only-administrators" name="Zorec" quiet>{t("Only administrators can change the AI settings.")}</Text></Section>;
  return <Loaded />;
}

function Loaded() {
  const t = useT();
  const { entries, error, reload } = useSettings();
  const { data, error: loadError } = useData<Data>("/api/zorec/settings", ["zorec.settings", "zorec.selection", "job"]);
  const why = error || loadError;
  if (why) return <Text id="ai/not-loaded" name={t("Problem")} value={why}><div className="banner warn" role="alert">{why}</div></Text>;
  return entries && data ? <Sources entries={entries} data={data} reload={reload} /> : <Loading />;
}

function Sources({ entries, data, reload }: { entries: Map<string, Entry>; data: Data; reload: () => unknown }) {
  const t = useT();
  const lang = useLang();
  const draft = useDraft(entries, reload);
  const [editing, setEditing] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [problem, setProblem] = useState("");
  const [searching, setSearching] = useState(data.selection.running);
  useEffect(() => setSearching(data.selection.running), [data]);

  const providers = (draft.value("ai/providers") ?? []) as Provider[];
  const active = (draft.value("ai/active") ?? null) as string | null;
  const fallback = (draft.value("ai/fallback") ?? null) as string | null;
  const capabilities = data.catalog.capabilities;
  const given = Object.fromEntries(capabilities.map((c) => [c.id, draft.value(`ai/permissions/${c.id}`) === true]));
  const requires = data.catalog.requires;
  const before = effective(data.settings.capabilities, requires);
  const after = effective(given, requires);
  const byId = Object.fromEntries(capabilities.map((c) => [c.id, c]));
  const gained = [...after].filter((c) => !before.has(c));
  const lost = [...before].filter((c) => !after.has(c));
  const sources: Option[] = [{ value: "", name: t("None") }, ...providers.map((p) => ({ value: p.id, name: p.label || p.id }))];

  const setProvider = (id: string, patch: Partial<Provider>) =>
    draft.set("ai/providers", providers.map((p) => (p.id === id ? { ...p, ...patch } : p)));
  function remove(id: string) {
    draft.set("ai/providers", providers.filter((p) => p.id !== id));
    if (active === id) draft.set("ai/active", null);
    if (fallback === id) draft.set("ai/fallback", null);
    const searched = (draft.value("ai/search/sources") ?? []) as string[];
    if (searched.includes(id)) draft.set("ai/search/sources", searched.filter((x) => x !== id));
    draft.setSecret(`ai/keys/${id}`, undefined);
  }

  function addFrom(preset: Preset) {
    const base = preset.id.replace(/[^a-z0-9-]/g, "");
    let id = base;
    for (let i = 2; providers.some((p) => p.id === id); i++) id = `${base}-${i}`;
    const p: Provider = {
      id, label: preset.label.split(" (")[0], kind: preset.kind, preset: preset.id, url: preset.url,
      model: null, context_tokens: preset.context_tokens, max_reply_tokens: 800, local: preset.local,
      command: preset.command, timeout_s: 180, ca_pem: null,
    };
    draft.set("ai/providers", [...providers, p]);
    if (!active) draft.set("ai/active", id);
    setAdding(false);
    setEditing(id);
  }

  async function search(): Promise<ActionResult> {
    setProblem("");
    setSearching(true);
    try {
      await api.post("/api/zorec/selection");
      return { ok: true };
    } catch (e) {
      const reason = (e as Error).message;
      setSearching(false);
      setProblem(reason);
      return { ok: false, reason };
    }
  }

  const last = data.selection.history[data.selection.history.length - 1];
  const mode = data.status.mode === "model" ? t("Zorec uses a language model") : t("Zorec works with rules");
  const external = given.external === true;
  const reach = entries.get("ai/search/reach")!;
  const permissions = t("Permissions");
  const commands = t("Commands");
  const searchName = t("Automatic model search");
  const described = (id: string, under: string, extra: Partial<Parameters<typeof Described>[0]> = {}) =>
    <Described draft={draft} id={id} under={under} {...extra} />;

  return (
    <div className="settings-ai">
      <Section id="ai/use" name={mode} state={data.status.mode === "model" ? "ok" : undefined}>
        <Text id="ai/status" name={mode} value={data.status.reason} quiet>{data.status.reason}</Text>
        {described("ai/enabled", "", { field: "ai-enabled" })}
        <Text id="ai/baseline" name={t("Works without AI")} value={data.catalog.baseline.join("; ")}>
          <h3>{t("Works without AI")}</h3>
          <p className="muted small">{t("These functions never need a model.")}</p>
          <ul className="checks">{data.catalog.baseline.map((b) => <li key={b}><Icon name="check" size={14} />{b}</li>)}</ul>
        </Text>
      </Section>

      <Section id="ai/models" name={t("Models")} sub={t("Where Zorec's answers come from. Keys are kept in OpenBao.")}
        action={<Button id="ai/providers/add" name={t("Add")} icon="plus" small effect="look" onPress={() => setAdding(true)} />}>
        <List id="ai/providers" name={t("Model sources")} items={providers} idOf={(p) => p.id} nameOf={(p) => p.label || p.id}
          empty={adding ? undefined : t("No model yet. Add a model server in your network or link a provider.")}>
          {(p) => <ProviderRow p={p} active={active === p.id} fallback={fallback === p.id} editing={editing === p.id}
            preset={data.presets.find((x) => x.id === p.preset)}
            stored={entries.get(`ai/keys/${p.id}`)?.set ?? false} typed={draft.secrets[`ai/keys/${p.id}`] ?? ""}
            onTyped={(v) => draft.setSecret(`ai/keys/${p.id}`, v || undefined)}
            onEdit={() => setEditing(editing === p.id ? null : p.id)}
            onChange={(patch) => setProvider(p.id, patch)}
            onRemove={() => remove(p.id)} />}
        </List>
        {adding && (
          <div className="settings-presets">
            {data.presets.map((pr) => (
              <Button key={pr.id} id={`ai/providers/preset/${pr.id}`} name={pr.label} effect="draft" onPress={() => addFrom(pr)}>
                <span className="settings-preset"><b>{pr.label}</b>
                  <span className="small">{pr.local ? t("In your network") : t("Cloud API")}{pr.note && ` · ${pr.note}`}</span></span>
              </Button>
            ))}
            <Button id="ai/providers/add-cancel" name={t("Cancel")} look="quiet" effect="look" onPress={() => setAdding(false)} />
          </div>
        )}
        {described("ai/active", "", { options: sources, field: "ai-active", after: (v) => { if (v && v === fallback) draft.set("ai/fallback", null); } })}
        {described("ai/fallback", "", { options: sources, field: "ai-fallback", after: (v) => { if (v && v === active) draft.set("ai/active", null); } })}
      </Section>

      <Section id="ai/permissions" name={permissions} sub={t("What Zorec may do. Each permission shows the functions it adds.")}>
        <div className="settings-rows">
          {capabilities.map((c) => {
            const blocked = given[c.id] && !after.has(c.id);
            const risk = { low: t("low risk"), medium: t("medium risk"), high: t("high risk") }[c.risk];
            const needs = blocked ? t("Needs: {list}", { list: (requires[c.id] ?? []).map((r) => byId[r]?.label ?? r).join(", ") }) : "";
            return (
              <div key={c.id}>
                {described(`ai/permissions/${c.id}`, permissions, { field: `cap-${c.id}` })}
                <Text id={`ai/permissions/${c.id}/adds`} name={c.label} value={[risk, ...c.features, needs].filter(Boolean).join("; ")}>
                  <State tone={c.risk === "high" ? "bad" : c.risk === "medium" ? "warn" : "ok"}>{risk}</State>
                  <ul className="small features">{c.features.map((f) => <li key={f}>{f}</li>)}</ul>
                  {needs && <p className="small warn-text">{needs}</p>}
                </Text>
              </div>
            );
          })}
          <ShareTyped on={data.share_typed} />
        </div>
        {(gained.length > 0 || lost.length > 0) && (
          <Text id="ai/permissions/diff" name={t("When you save")}
            value={[...gained.flatMap((c) => byId[c]?.features.map((f) => `+ ${f}`) ?? []), ...lost.flatMap((c) => byId[c]?.features.map((f) => `− ${f}`) ?? [])].join("; ")}>
            <div className="diff" aria-live="polite">
              <b>{t("When you save")}</b>
              {gained.map((c) => <div key={c} className="plus">{byId[c]?.features.map((f) => <div key={f}>+ {f}</div>)}</div>)}
              {lost.map((c) => <div key={c} className="minus">{byId[c]?.features.map((f) => <div key={f}>− {f}</div>)}</div>)}
            </div>
          </Text>
        )}
      </Section>

      <Section id="ai/commands" name={commands}
        sub={t("What Zorec runs on hosts and in containers without asking. Blocked commands never run, and the kill switch stops every automatic run.")}>
        {([["ai/commands/consoles", "console", "console"], ["ai/commands/chat", "chat", "execute"]] as const).map(([id, key, needed]) => {
          const locked = !after.has(needed);
          const sentence = { off: t("Zorec proposes no commands here."), confirm: t("Each command waits for your click or Enter."), read_only: t("Commands that only look (logs, status, processes) run at once; changes wait for you."), auto: t("Everything that is not blocked runs at once. Every command is in the audit trail.") }[draft.value(id) as ExecMode];
          return <div key={key}>{described(id, commands, { look: "chips", help: locked ? undefined : sentence, disabled: locked && t("Needs the permission “{name}”.", { name: byId[needed]?.label ?? key }) })}</div>;
        })}
        {described("ai/commands/rounds", "", { field: "execution-rounds" })}
      </Section>

      <Section id="ai/search" name={searchName}
        sub={t("Tests the models your providers offer with fixed checks in the maintenance window and switches only to a better one. The previous model stays as a fallback.")}
        action={<Button id="ai/search/now" name={searching ? t("Testing models …") : t("Search now")} icon="refresh" small effect="change" by="person" call="POST /api/zorec/selection"
          busy={searching} disabled={!data.settings.enabled && t("Switch AI on and save it first.")} onPress={search} />}>
        {problem && <Text id="ai/search/why" name={t("Why nothing changed")} value={problem}><div className="banner warn small" role="alert">{problem}</div></Text>}
        {described("ai/search/enabled", searchName, { field: "selection-enabled" })}
        {described("ai/search/switch", searchName, { field: "selection-auto" })}
        {described("ai/search/prefer", searchName, { look: "chips" })}
        <Setting id="ai/search/reach" name={reach.name.replace(/^.*?:\s*/, "")} type="choice" look="chips"
          options={(reach.limits.options ?? []).map((o) => ({ value: String(o.value), name: o.label, disabled: o.value !== "local" && !external }))}
          value={external ? String(draft.value("ai/search/reach")) : "local"} onChange={(v) => draft.set("ai/search/reach", v)}
          edited={draft.changed.includes("ai/search/reach")}
          help={external ? undefined : t("Subscriptions and cloud APIs receive what Zorec asks: allow sending fleet data out of your network under Permissions to let the search choose them.")} />
        {described("ai/search/days", searchName, { field: "selection-interval" })}
        {described("ai/search/most", searchName)}
        {described("ai/search/only", searchName, { field: "selection-include" })}
        {described("ai/search/never", searchName, { field: "selection-exclude" })}
        {described("ai/search/sources", searchName, { options: providers.map((p) => ({ value: p.id, name: p.label || p.id })) })}
        {last && (
          <div>
            <Text id="ai/search/last" name={t("Last search")} value={t("Last search {time}: {reason}", { time: when(last.ran_at, lang), reason: t(last.reason) })} quiet>
              {t("Last search {time}: {reason}", { time: when(last.ran_at, lang), reason: t(last.reason) })}
            </Text>
            <Table id="ai/search/results" name={t("Last search")} items={last.results}
              idOf={(r) => encodeURIComponent(`${r.provider}:${r.model}`)} nameOf={(r) => r.model}
              columns={[
                { key: "model", name: t("Model"), cell: (r) => <><b>{r.model}</b><div className="small muted">{providers.find((p) => p.id === r.provider)?.label ?? r.provider}</div></> },
                ...CASES.map((c) => ({ key: c, name: t(caseLabel(c)), cell: (r: Decision["results"][number]) => (r.passed.includes(c) ? <State tone="ok">✓</State> : r.failed.includes(c) ? <State tone="bad">✗</State> : "–") })),
                { key: "time", name: t("Time"), cell: (r) => (r.error ? <span className="warn-text">{r.error}</span> : `${r.seconds.toFixed(1)} s`) },
                { key: "best", name: t("best"), cell: (r) => last.best?.model === r.model && last.best.provider === r.provider && <State tone="info">{t("best")}</State> },
              ]} />
          </div>
        )}
      </Section>

      {/* Below the settings above: while it loads, its height changes. */}
      <ModelService />
      <GestureGallery />

      <Band id="ai/band" draft={draft} save={() => draft.save()} />
    </div>
  );
}

/** Whether Zorec's model may read typed text: prepares the job that switches it. */
function ShareTyped({ on }: { on: boolean }) {
  const t = useT();
  const { start, dialog, busy } = useJobFlow(() => "/settings?tab=ai");
  return (
    <div data-testid="share-typed">
      <Setting id="ai/share-typed" name={t("Share typed values with Zorec")} type="read" value={on ? t("on") : t("off")}
        help={t("When off, the language model only learns that a field is filled in and how long the text is. When on, it reads the text too. Secrets and passwords stay out in every case.")}>
        <Button id="ai/share-typed/switch" name={on ? t("Stop sharing typed values") : t("Share typed values")} action="switch" effect="change" by="person" call="POST /api/zorec/share-typed" small busy={busy}
          onPress={() => start(() => api.post<Job>("/api/zorec/share-typed", { on: !on }))} />
      </Setting>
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

function caseLabel(c: string) {
  return { severity: "Findings", injection: "Manipulation", action: "Actions", context: "Long data" }[c] ?? c;
}

function ProviderRow(props: {
  p: Provider; active: boolean; fallback: boolean; editing: boolean; preset?: Preset; stored: boolean; typed: string;
  onTyped: (v: string) => void; onEdit: () => void; onChange: (patch: Partial<Provider>) => void; onRemove: () => void;
}) {
  const t = useT();
  const tn = useTn();
  const lang = useLang();
  const { p } = props;
  const [models, setModels] = useState<string[]>([]);
  const [catalog, setCatalog] = useState<ModelCatalogEntry[]>([]);
  const [listLoaded, setListLoaded] = useState(false);
  const [test, setTest] = useState<{ ok: boolean; error: string | null; reply: { text: string; seconds: number } | null } | null>(null);
  const [testing, setTesting] = useState(false);
  const selected = catalog.find((entry) => entry.id === p.model);
  const catalogStates = { fresh: t("Model list up to date"), stale: t("Model list may be out of date"), unavailable: t("Model availability could not be checked") };
  const at = `ai/providers/${p.id}`;

  // With a key somebody just typed, sending it is theirs alone: the address could have changed.
  const sends = props.typed ? "person" as const : undefined;
  const asks = p.url ? t("OpsTend asks the model service at {address}.", { address: p.url }) : undefined;

  async function check(listOnly: boolean): Promise<ActionResult> {
    setTesting(true);
    try {
      const r = await api.post<ProviderCheck>(
        "/api/zorec/providers/test", { provider: { ...p, has_key: undefined }, api_key: props.typed || null, list_only: listOnly });
      setModels(r.models);
      setCatalog(r.catalog);
      setListLoaded(r.models.length > 0 || (listOnly && r.ok));
      setTest(r);
      if (!listOnly && !p.model && r.models.length) props.onChange({ model: r.models[0] });
      return r.ok ? { ok: true } : { ok: false, reason: r.error ?? "" };
    } catch (e) {
      const reason = (e as Error).message;
      setTest({ ok: false, error: reason, reply: null });
      return { ok: false, reason };
    } finally {
      setTesting(false);
    }
  }

  const about = `${p.model || t("no model selected")} · ${staysInside(p) ? t("in your network") : t("outside your network")} · ${tn("{n} token context", "{n} tokens context", p.context_tokens, { n: p.context_tokens.toLocaleString() })}`;
  const found = test && (test.ok
    ? [test.reply && t("Answered in {s} s", { s: test.reply.seconds }), tn("{n} model", "{n} models", models.length, { n: models.length })].filter(Boolean).join(" · ")
    : test.error ?? "");
  const facts = selected && [selected.backend, catalogStates[selected.state],
    selected.access === "unconfirmed" ? t("Access for this account is unconfirmed") : null,
    selected.checked_at ? t("Last checked {time}", { time: when(selected.checked_at, lang) }) : null,
  ].filter(Boolean).join(" · ");
  const missing = listLoaded && !!p.model && !models.includes(p.model) && t("The selected model is missing from the current list.");

  return (
    <div className="settings-source">
      <div className="row">
        <div className="settings-entry">
          <b>{p.label}</b> {props.active && <State tone="info">{t("active")}</State>} {props.fallback && <State tone="plain">{t("fallback")}</State>}
          <Text id={`${at}/about`} name={p.label} value={about} quiet><span className="small">{about}</span></Text>
          {p.kind === "cli" && <Text id={`${at}/gone`} name={t("Problem")} value={t("OpsTend no longer runs a command line tool for a subscription on its nodes: run the AI gateway under Model service, sign in there and add it here as a source in your network.")}>
            <div className="banner warn small">{t("OpsTend no longer runs a command line tool for a subscription on its nodes: run the AI gateway under Model service, sign in there and add it here as a source in your network.")}</div></Text>}
        </div>
        <Button id={`${at}/edit`} name={props.editing ? t("Close") : t("Edit")} small effect="look" pressed={props.editing} onPress={props.onEdit} />
      </div>
      {props.editing && (
        <div className="settings-rows settings-asked">
          {props.preset?.note && <Text id={`${at}/note`} name={p.label} value={props.preset.note}><div className="banner info small">{props.preset.note}</div></Text>}
          {props.preset?.docs && <Link id={`${at}/documentation`} name={t("Documentation")} href={props.preset.docs} />}
          <Field id={`${at}/label`} name={t("Name")} field={`${p.id}-label`} value={p.label} onChange={(v) => props.onChange({ label: v })} />
          {p.kind !== "cli" && p.kind !== "anthropic" && <Field id={`${at}/url`} name={t("Address")} field={`${p.id}-url`} value={p.url ?? ""} placeholder="https://10.0.0.5:11434/v1" onChange={(v) => props.onChange({ url: v })} />}
          <Field id={`${at}/model`} name={t("Model")} field={`${p.id}-model`} value={p.model ?? ""} onChange={(v) => props.onChange({ model: v || null })}
            help={(facts || missing) ? <>{facts}{facts && missing && " · "}{missing}</> : undefined} />
          {models.length > 0 && <Choice id={`${at}/models`} name={t("Models in the list")} field={`${p.id}-models`} value={models.includes(p.model ?? "") ? p.model! : ""}
            options={[{ value: "", name: "–" }, ...models.map((m) => ({ value: m, name: m }))]} onChange={(v) => { if (v) props.onChange({ model: v }); }} />}
          <Field id={`${at}/context`} name={t("Context (tokens)")} type="number" field={`${p.id}-context`} min={1024} step={1024} value={String(p.context_tokens)} onChange={(v) => props.onChange({ context_tokens: Number(v) })} />
          {p.kind !== "cli" && <Setting id={`ai/keys/${p.id}`} name={t("API key")} type="secret" field={`${p.id}-key`} set={props.stored} typed={props.typed} onTyped={props.onTyped}
            origin={props.stored ? t("stored – enter a new one to replace it") : p.local ? t("optional") : undefined} />}
          {p.kind !== "cli" && p.kind !== "anthropic" && <Field id={`${at}/ca`} name={t("Own certificate authority")} field={`${p.id}-ca`} lines={4} mono value={p.ca_pem ?? ""} placeholder="-----BEGIN CERTIFICATE-----" onChange={(v) => props.onChange({ ca_pem: v || null })} />}
          <Switch id={`${at}/local`} name={t("This model runs in my network (no data leaves it)")} on={p.local} onChange={(v) => props.onChange({ local: v })} />
          <div className="row">
            <Button id={`${at}/test`} name={t("Test")} icon="play" small effect="change" by={sends} call="POST /api/zorec/providers/test" asks={asks} busy={testing} onPress={() => check(false)} />
            <Button id={`${at}/list`} name={t("Load model list")} small effect="change" by={sends} call="POST /api/zorec/providers/test" asks={asks} busy={testing} onPress={() => check(true)} />
            <Button id={`${at}/remove`} name={t("Remove")} look="danger" small effect="draft" onPress={props.onRemove} />
          </div>
          {found && <Text id={`${at}/tested`} name={t("Test")} value={found}><span className={test!.ok ? "ok-text small" : "warn-text small"} role="status">{found}</span></Text>}
        </div>
      )}
    </div>
  );
}
