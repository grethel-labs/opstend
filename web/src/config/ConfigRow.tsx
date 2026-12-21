import { useState } from "react";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { href, useLang, useT, when } from "../lib";
import { BindingValue, TYPED } from "./Binding";
import type { Service } from "../subscriptions/model";
import type { ConfigItem, Origin, Target } from "./types";

/** Where a connected service is set up, by its slot. */
function useSlotPage() {
  const t = useT();
  return (slot: string): { path: string; label: string } | undefined => ({
    "ai-model": { path: "/settings?tab=inference", label: t("Set up Inference") },
    "public-entry": { path: "/settings?tab=entry", label: t("Set up public access") },
  } as Record<string, { path: string; label: string }>)[slot];
}
const TONE: Record<Origin, string> = { default: "plain", person: "info", generated: "ok", composed: "plain", service: "info", subscription: "abo" };

export function OriginPill({ origin }: { origin: Origin }) {
  const t = useT();
  const label: Record<Origin, string> = {
    default: t("Default"), person: t("Set by a person"), generated: t("Generated"), composed: t("Composed"),
    service: t("From a service"), subscription: t("From a subscription"),
  };
  return <span className={`pill ${TONE[origin]}`}>{label[origin]}</span>;
}

/** A variable, file or action name: a path may break after each "/", nothing breaks inside a word. */
function TargetName({ name, path }: { name: string; path: boolean }) {
  const parts = path ? name.split(/(?<=\/)/) : [name];
  return <code className={`cfg-name ${path ? "path" : "env"}`} title={name}>{parts.map((part, i) => <span key={i}>{part}{i < parts.length - 1 && <wbr />}</span>)}</code>;
}

export function GoesTo({ targets, withService }: { targets: Target[]; withService: boolean }) {
  const t = useT();
  if (targets.length === 0) return <span className="muted">–</span>;
  return (
    <ul className="cfg-targets">
      {targets.map((x, i) => (
        <li key={i}>
          {x.kind === "file" ? <>{t("file")} </> : x.kind === "action" ? <>{t("action")} </> : null}
          <TargetName name={x.name} path={x.kind === "file"} />
          {withService && <span className="muted"> · {x.service ? t("service {name}", { name: x.service }) : t("all services")}</span>}
        </li>
      ))}
    </ul>
  );
}

type Props = {
  workload: string; item: ConfigItem; marked: boolean; canAct: boolean; isAdmin: boolean; vaultOpen: boolean; locked: boolean;
  withService: boolean; value: unknown; typed: string | undefined;
  onValue: (v: unknown) => void; onTyped: (v: string | undefined) => void;
  /** Only for a subscription credential: its service on the page Subscriptions, the binding chosen (or the one there is). */
  service?: Service; bound?: string; onBind?: (holder: string) => void;
};

/** One value: label and help, the value (a secret as dots with its age), where it comes from, where it goes. */
export function ConfigRow(p: Props) {
  const t = useT();
  const lang = useLang();
  const slotPage = useSlotPage();
  const { item } = p;
  const [shown, setShown] = useState<string | null>(null);
  const [error, setError] = useState("");
  const secret = item.type === "secret";
  // A subscription credential takes its value from the entry it is bound to; it is typed here only after "Type it instead".
  const bound = item.subscription ? (p.bound ?? item.subscription.bound_to) : null;
  const typedNow = bound === TYPED;
  const mayEdit = p.canAct && item.editable && !p.locked && item.origin !== "service" && (item.subscription ? typedNow : item.origin !== "subscription");
  const slot = item.origin === "service" ? slotPage(item.name) : undefined;

  async function reveal() {
    setError("");
    try {
      setShown((await api.post<{ value: string }>(`/api/workloads/${encodeURIComponent(p.workload)}/secrets/${encodeURIComponent(item.name)}/reveal`, {})).value);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  let value;
  if (item.subscription && !typedNow) {
    value = <BindingValue item={item} service={p.service} bound={bound ?? ""} changed={bound !== item.subscription.bound_to}
      mayBind={p.canAct && item.editable && !p.locked} onBind={(h) => p.onBind?.(h)} />;
  } else if (secret) {
    value = (
      <div className="stack small">
        {p.typed !== undefined ? (
          <input className="field" type="password" autoComplete="new-password" name={`cfg-${item.name}`} aria-label={item.label} value={p.typed} onChange={(e) => p.onTyped(e.target.value)} />
        ) : item.set ? (
          <span><span className="cfg-dots" aria-label={t("hidden")}>••••••••</span>{item.changed_at && <span className="muted"> · {t("changed {when}", { when: when(item.changed_at, lang) })}</span>}</span>
        ) : <span className="muted">{t("not set")}</span>}
        {shown !== null && <code className="secret-value">{shown}</code>}
        {item.subscription && <BindingValue item={item} service={p.service} bound={TYPED} changed={item.subscription.bound_to !== TYPED}
          mayBind={p.canAct && item.editable && !p.locked} onBind={(h) => p.onBind?.(h)} />}
      </div>
    );
  } else if (mayEdit) {
    const v = p.value;
    value = item.type === "boolean"
      ? <input type="checkbox" name={`cfg-${item.name}`} aria-label={item.label} checked={v === true || v === "true"} onChange={(e) => p.onValue(e.target.checked)} />
      : item.type === "select"
        ? <select className="field" name={`cfg-${item.name}`} aria-label={item.label} value={String(v ?? "")} onChange={(e) => p.onValue(e.target.value)}>{item.options.map((o) => <option key={o}>{o}</option>)}</select>
        : <input className="field" name={`cfg-${item.name}`} aria-label={item.label} type={item.type === "number" ? "number" : "text"} value={String(v ?? "")}
            onChange={(e) => p.onValue(item.type === "number" ? (e.target.value === "" ? "" : Number(e.target.value)) : e.target.value)} />;
  } else {
    const v = item.value;
    value = v === null || v === undefined || v === "" ? <span className="muted">{item.set ? "–" : t("not set")}</span>
      : typeof v === "boolean" ? <span>{v ? t("Yes") : t("No")}</span> : <span className="cfg-value">{String(v)}</span>;
  }

  const vaultWhy = t("Waits for OpenBao");
  return (
    <div className={`cfg-row${p.marked ? " changed" : ""}${!item.editable && item.why_not ? " fixed" : ""}`} data-testid={`cfg-row-${item.name}`} data-changed={p.marked ? "true" : undefined}>
      <div className="cfg-label">
        <b>{item.label}</b>
        {item.required && !item.set && <span className="pill warn">{t("Required")}</span>}
        {p.marked && <span className="pill info">{t("changed")}</span>}
        {item.help && <span className="small muted">{item.help}</span>}
        {!item.editable && item.why_not && <span className="small muted cfg-lock"><Icon name="lock" size={14} /><span><span className="sr-only">{t("Cannot be changed here:")} </span>{item.why_not}</span></span>}
      </div>
      <div className="cfg-val">
        {value}
        <div className="cfg-act">
        {secret && mayEdit && p.typed === undefined && (
          <button type="button" className="btn small" disabled={!p.vaultOpen} title={p.vaultOpen ? undefined : vaultWhy} onClick={() => p.onTyped("")}>{item.set ? t("Change") : t("Set")}</button>
        )}
        {secret && p.typed !== undefined && !item.subscription && <button type="button" className="btn small ghost" onClick={() => p.onTyped(undefined)}>{t("Cancel")}</button>}
        {secret && item.revealable && p.isAdmin && (shown === null
          ? <button type="button" className="btn small" disabled={!p.vaultOpen} title={p.vaultOpen ? undefined : vaultWhy} onClick={() => void reveal()}>{t("Show")}</button>
          : <button type="button" className="btn small ghost" onClick={() => setShown(null)}>{t("Hide")}</button>)}
        {slot && <a className="btn small" href={href(slot.path)}>{slot.label}</a>}
        </div>
      </div>
      <div className="cfg-origin"><OriginPill origin={item.origin} /></div>
      <div className="cfg-goes"><span className="cfg-k">{t("Goes to")}</span><GoesTo targets={item.targets} withService={p.withService} /></div>
      {error && <div className="banner error small cfg-error" role="alert">{error}</div>}
    </div>
  );
}
