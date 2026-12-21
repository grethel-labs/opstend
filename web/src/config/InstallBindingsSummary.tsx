import type { SettingSpec } from "../components/AppControls";
import { Card } from "../components/ui";
import { useT } from "../lib";
import type { Subscriptions } from "../subscriptions/model";
import { choices, TYPED, useHolderLabel } from "./Binding";

/** In the step Check: whose entry each subscription service of the new application takes. */
export function InstallBindingsSummary({ services, subs, bindings }: {
  services: Map<string, SettingSpec[]>; subs: Subscriptions | null; bindings: Record<string, string>;
}) {
  const t = useT();
  const label = useHolderLabel();
  return (
    <Card title={t("Subscription credentials")}>
      <ul className="sub-used" data-testid="install-bindings-summary">
        {[...services.keys()].map((id) => {
          const service = subs?.services.find((s) => s.id === id);
          const bound = bindings[id] ?? TYPED;
          const mine = choices(service, TYPED).find((o) => o.holder === bound)?.mine ?? false;
          return <li key={id}>{service?.name ?? id}: {label(bound, mine)}</li>;
        })}
      </ul>
    </Card>
  );
}
