import { Fragment, useState } from "react";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { Button, Link, Setting, State, type ActionResult, type Tone } from "../elements";
import { useT } from "../lib";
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
const TONE: Record<Origin, Tone> = { default: "plain", person: "info", generated: "ok", composed: "plain", service: "info", subscription: "info" };

export function useOriginLabel() {
  const t = useT();
  return (origin: Origin) => ({
    default: t("Default"), person: t("Set by a person"), generated: t("Generated"), composed: t("Composed"),
    service: t("From a service"), subscription: t("From a subscription"),
  })[origin];
}

/** A variable, file or action name: a path may break after each "/", nothing breaks inside a word. */
function TargetName({ name, path }: { name: string; path: boolean }) {
  const parts = path ? name.split(/(?<=\/)/) : [name];
  return <code className={`cfg-name ${path ? "path" : "env"}`} title={name}>{parts.map((part, i) => <Fragment key={i}>{part}{i < parts.length - 1 && <wbr />}</Fragment>)}</code>;
}

export function GoesTo({ targets, withService }: { targets: Target[]; withService: boolean }) {
  const t = useT();
  if (targets.length === 0) return null;
  return (
    <ul className="cfg-targets" aria-label={t("Goes to")}>
      {targets.map((x, i) => (
        <li key={i}>
          <span aria-hidden="true">→ </span>
          {x.kind === "file" ? <>{t("file")} </> : x.kind === "action" ? <>{t("action")} </> : null}
          <TargetName name={x.name} path={x.kind === "file"} />
          {withService && <span className="muted"> · {x.service ? t("service {name}", { name: x.service }) : t("all services")}</span>}
        </li>
      ))}
    </ul>
  );
}

type Props = {
  id: string; workload: string; item: ConfigItem; marked: boolean; canAct: boolean; isAdmin: boolean; vaultOpen: boolean; locked: boolean;
  withService: boolean; value: unknown; typed: string | undefined;
  onValue: (v: unknown) => void; onTyped: (v: string | undefined) => void;
  /** Only for a subscription credential: its service on the page Subscriptions, the binding chosen (or the one there is). */
  service?: Service; bound?: string; onBind?: (holder: string) => void;
  onTake?: () => Promise<ActionResult>;
};

/** One value: label and help, the value (a secret as dots with its age), where it comes from, where it goes. */
export function ConfigRow(p: Props) {
  const t = useT();
  const originLabel = useOriginLabel();
  const slotPage = useSlotPage();
  const { item, id } = p;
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

  const vaultWhy = !p.vaultOpen && t("Waits for OpenBao");
  const binding = item.subscription && (
    <BindingValue id={id} item={item} service={p.service} bound={typedNow ? TYPED : bound ?? ""} changed={(typedNow ? TYPED : bound) !== item.subscription.bound_to}
      mayBind={p.canAct && item.editable && !p.locked} onBind={(h) => p.onBind?.(h)} onTake={p.onTake} />
  );
  const buttons = (
    <>
      {secret && mayEdit && p.typed === undefined && (
        <Button id={`${id}/change`} name={item.set ? t("Change") : t("Set")} action="type-secret" effect="draft" by="person" small disabled={vaultWhy} onPress={() => p.onTyped("")} />
      )}
      {secret && p.typed !== undefined && !item.subscription && <Button id={`${id}/cancel`} name={t("Cancel")} effect="draft" look="quiet" small onPress={() => p.onTyped(undefined)} />}
      {secret && item.revealable && p.isAdmin && (shown === null
        ? <Button id={`${id}/reveal`} name={t("Show")} action="reveal" effect="look" by="person" small disabled={vaultWhy} onPress={() => void reveal()} />
        : <Button id={`${id}/hide`} name={t("Hide")} effect="look" look="quiet" small onPress={() => setShown(null)} />)}
      {slot && <Link id={`${id}/setup`} name={slot.label} look="plain" small to={slot.path} />}
    </>
  );
  const required = item.required && !item.set && t("Required");
  const common = {
    id, name: item.label, missing: required, edited: p.marked,
    "data-testid": `cfg-row-${item.name}`, "data-changed": p.marked ? "true" : undefined,
    className: !item.editable && item.why_not ? "fixed" : undefined,
    help: item.help || undefined,
    lockNote: !item.editable && item.why_not ? (
      <span className="help cfg-lock"><Icon name="lock" size={14} /><span><span className="sr-only">{t("Cannot be changed here:")} </span>{item.why_not}</span></span>
    ) : undefined,
    origin: (
      <span className="cfg-origin">
        <State tone={TONE[item.origin]}>{originLabel(item.origin)}</State>
        <GoesTo targets={item.targets} withService={p.withService} />
        {error && <span className="banner error small" role="alert">{error}</span>}
      </span>
    ),
  };
  const extra = <>{shown !== null && <code className="secret-value">{shown}</code>}{buttons}</>;

  if (item.subscription && !typedNow) {
    return <Setting {...common} type="read" value="">{binding}{extra}</Setting>;
  }
  if (secret) {
    return (
      <Setting {...common} type="secret" set={item.set} changedAt={item.changed_at} field={`cfg-${item.name}`} typed={p.typed} onTyped={(v) => p.onTyped(v)}>
        {extra}{binding}
      </Setting>
    );
  }
  if (!mayEdit) {
    const v = item.value;
    const text = v === null || v === undefined || v === "" ? (item.set ? "–" : t("not set")) : typeof v === "boolean" ? (v ? t("Yes") : t("No")) : String(v);
    return <Setting {...common} type="read" value={text}>{slot ? buttons : undefined}</Setting>;
  }
  const v = p.value;
  const field = `cfg-${item.name}`;
  if (item.type === "boolean") return <Setting {...common} type="yes-no" field={field} value={v === true || v === "true"} onChange={p.onValue} />;
  if (item.type === "select") {
    return <Setting {...common} type="choice" field={field} value={String(v ?? "")} options={item.options.map((o) => ({ value: o, name: o }))} onChange={p.onValue} />;
  }
  return item.type === "number"
    ? <Setting {...common} type="number" field={field} value={String(v ?? "")} onChange={(x) => p.onValue(x === "" ? "" : Number(x))} />
    : <Setting {...common} type="text" field={field} value={String(v ?? "")} onChange={p.onValue} />;
}
