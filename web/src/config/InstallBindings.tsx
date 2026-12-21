import type { SettingSpec } from "../components/AppControls";
import { useT } from "../lib";
import { personOf, type Subscriptions } from "../subscriptions/model";
import { choices, TYPED, useHolderLabel } from "./Binding";

/** The services an adapter takes from a subscription, each with its settings. */
export function subscribedServices(settings: SettingSpec[]): Map<string, SettingSpec[]> {
  const out = new Map<string, SettingSpec[]>();
  for (const s of settings) if (s.subscription) out.set(s.subscription.service, [...(out.get(s.subscription.service) ?? []), s]);
  return out;
}

/** What an installation starts with: the household's entry where there is one, else typed in. */
export function defaultBindings(services: string[], subs: Subscriptions | null): Record<string, string> {
  const has = (id: string) => !!subs?.services.find((s) => s.id === id)?.holders.some((h) => h.holder === "household");
  return Object.fromEntries(services.map((id) => [id, has(id) ? "household" : TYPED]));
}

/** Whether a setting's value comes from a subscription under `bindings` (not typed in). */
export const fromSubscription = (s: SettingSpec, bindings: Record<string, string>) =>
  !!s.subscription && (bindings[s.subscription.service] ?? TYPED) !== TYPED;

type Props = {
  services: Map<string, SettingSpec[]>; subs: Subscriptions | null;
  bindings: Record<string, string>; onBind: (service: string, holder: string) => void;
};

/** Per service of a subscription: which entry the new application uses, or "Type it instead".
 * Typed in, the settings' own fields are shown by the installation as before. */
export function InstallBindings({ services, subs, bindings, onBind }: Props) {
  const t = useT();
  const label = useHolderLabel();
  const found: Record<string, string> = {
    "vault-person": t("The value lies in Vaultwarden."), "vault-household": t("The value lies in Vaultwarden."),
    "openbao-person": t("The value lies in OpenBao."), "openbao-household": t("The value lies in OpenBao."),
  };
  return (
    <div className="stack install-bindings" data-testid="install-bindings">
      <h3>{t("Subscription credentials")}</h3>
      <p className="muted small">{t("Looked up when OpsTend installs, then kept with the application. Nothing to type for an entry that is there.")}</p>
      {[...services.entries()].map(([id, settings]) => {
        const service = subs?.services.find((s) => s.id === id);
        const bound = bindings[id] ?? TYPED;
        const options = choices(service, TYPED);
        const mine = options.find((o) => o.holder === bound)?.mine ?? false;
        const where = service?.holders.find((h) => h.holder === bound)?.found_in;
        return (
          <div key={id} className="stack small cfg-binding" data-testid={`install-bind-${id}`}>
            <span>
              <b>{service?.name ?? id}</b> · {settings.map((s) => s.label).join(", ")}
            </span>
            <label className="lbl small">{t("Use")}
              <select className="field" name={`install-bind-${id}`} value={bound} onChange={(e) => onBind(id, e.target.value)}>
                {options.map((o) => (
                  <option key={o.holder} value={o.holder} disabled={!o.has}>
                    {label(o.holder, o.mine, true)}{o.has ? "" : ` (${t("no entry yet")})`}
                  </option>
                ))}
                <option value={TYPED}>{t("Type it instead")}</option>
              </select>
            </label>
            {bound !== TYPED && where && found[where] && (
              <span className="muted">{found[where]}</span>
            )}
            {personOf(bound) && !mine && (
              <span data-testid={`install-bind-note-${id}`}>
                {t("The application gets the value of {person}; {person} sees this under My subscriptions.", { person: personOf(bound) ?? "" })}
              </span>
            )}
          </div>
        );
      })}
    </div>
  );
}
