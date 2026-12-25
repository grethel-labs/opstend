import { Button, Choice, State, type ActionResult } from "../elements";
import { useT } from "../lib";
import { personOf, type Service } from "../subscriptions/model";
import type { ConfigItem } from "./types";

export const TYPED = "typed";

/** Who a binding names, for a person: "the household's entry", "anna's entry", "typed in". */
export function useHolderLabel() {
  const t = useT();
  return (holder: string, mine = false, start = false) =>
    holder === "household" ? (start ? t("The household's entry") : t("the household's entry"))
      : holder === TYPED ? (start ? t("Typed in") : t("typed in"))
        : mine ? (start ? t("Your entry") : t("your entry")) : t("{name}'s entry", { name: personOf(holder) ?? holder });
}

/** The holders a person may bind a service to: an administrator every holder with an entry, others
 * the household and their own entry (what `GET /api/subscriptions` shows them anyway). The binding
 * that is there now stays in the list, even when it names somebody else, so it can be read. */
export function choices(service: Service | undefined, current: string): { holder: string; mine: boolean; has: boolean }[] {
  const holders = service?.holders ?? [];
  const seen = new Map<string, { holder: string; mine: boolean; has: boolean }>();
  seen.set("household", { holder: "household", mine: false, has: holders.some((h) => h.holder === "household") });
  for (const h of holders) if (h.holder !== "household" && !seen.has(h.holder)) seen.set(h.holder, { holder: h.holder, mine: h.mine, has: true });
  if (current !== TYPED && !seen.has(current)) seen.set(current, { holder: current, mine: false, has: false });
  return [...seen.values()];
}

type Props = {
  item: ConfigItem; service: Service | undefined; bound: string; changed: boolean;
  mayBind: boolean; onBind: (holder: string) => void;
  /** The id of the setting this belongs to. */
  id: string;
  /** Ask for the job that takes a changed value over, offered when none waits. */
  onTake?: () => Promise<ActionResult>;
};

/** The value of a subscription credential: whose entry it takes, where it is found, what is off;
 * and, for an operator, which entry to use or "Type it instead". */
export function BindingValue({ item, service, bound, changed, mayBind, onBind, onTake, id }: Props) {
  const t = useT();
  const label = useHolderLabel();
  const sub = item.subscription;
  if (!sub) return null;
  const found: Record<string, string> = {
    "vault-person": t("found in Vaultwarden"), "vault-household": t("found in Vaultwarden"),
    "openbao-person": t("found in OpenBao"), "openbao-household": t("found in OpenBao"),
    typed: "", nowhere: t("found nowhere"), gone: t("no longer found"),
  };
  const tone: Record<string, string> = { changed: "warn", gone: "warn", unreadable: "warn", waits: "scheduled" };
  const pill: Record<string, string> = { changed: t("Changed at the source"), gone: t("Gone at the source"), waits: t("Waits for OpenBao"), unreadable: t("Cannot be read now") };
  const name = service?.name ?? sub.service;
  const options = choices(service, sub.bound_to);
  return (
    <div className="stack small cfg-binding" data-testid={`cfg-binding-${item.name}`}>
      <span>
        <b>{name}</b> · {label(bound, options.find((o) => o.holder === bound)?.mine)}
        {!changed && found[sub.found_in] && <span className="muted"> · {found[sub.found_in]}</span>}
      </span>
      {/* Only a user name is ever answered: the household's, or one's own (never another person's). */}
      {!changed && typeof item.value === "string" && item.value !== "" && <span className="cfg-value">{item.value}</span>}
      {!changed && sub.state && sub.note && (
        <span className={`cfg-note ${tone[sub.state] ?? "warn"}`} role="note">
          <State tone={tone[sub.state] === "scheduled" ? "info" : "warn"}>{pill[sub.state] ?? sub.state}</State> {sub.note}
        </span>
      )}
      {!changed && sub.take && mayBind && onTake && (
        <div><Button id={`${id}/take`} name={t("Take the new value over")} effect="change" small call="POST /api/subscriptions/follow/{}" onPress={onTake} /></div>
      )}
      {changed && personOf(bound) && !options.find((o) => o.holder === bound)?.mine && (
        <span className="small" data-testid={`cfg-bind-note-${sub.service}`}>
          {t("The application gets the value of {person}; {person} sees this under My subscriptions.", { person: personOf(bound) ?? "" })}
        </span>
      )}
      {mayBind && (
        <Choice id={`${id}/use`} name={t("Use")} field={`cfg-bind-${sub.service}`} value={bound} onChange={onBind}
          options={[
            ...options.map((o) => ({
              value: o.holder,
              name: label(o.holder, o.mine, true) + (o.has ? "" : o.holder === sub.bound_to ? ` (${t("bound now")})` : ` (${t("no entry yet")})`),
              disabled: !o.has && o.holder !== sub.bound_to && o.holder !== "household",
            })),
            { value: TYPED, name: t("Type it instead") },
          ]} />
      )}
    </div>
  );
}
