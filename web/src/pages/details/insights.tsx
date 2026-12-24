// What OpsTend noticed about this thing, with the way to fix it.
import { api, type Insight, type Job } from "../../api";
import { useJobFlow } from "../../components/jobFlow";
import { Button, List, Section, type ActionResult } from "../../elements";
import { useCan, useT } from "../../lib";

export function InsightList({ items }: { items: Insight[] }) {
  const t = useT();
  const flow = useJobFlow();
  const canAct = useCan("operator");
  if (items.length === 0) return null;
  const fix = (i: Insight): Promise<ActionResult> => flow.start(() => api.post<Job>(`/api/network/insights/${i.id}/fix`));
  return (
    <Section id="insights" name={t("Insights")} flush>
      <List id="insights/list" name={t("Insights")} items={items} idOf={(i) => i.id} nameOf={(i) => i.title}>
        {(i) => (
          <div className={`item sev-stripe ${i.severity}`}>
            <span className="title">{i.title}</span>
            <span className="muted small">{i.detail}</span>
            {i.fix?.unavailable && <span className="small"><b>{t("Not possible from OpsTend yet:")}</b> {i.fix.unavailable}</span>}
            {i.fix && canAct && !i.fix.unavailable && <div><Button id={`insights/list/${i.id}/fix`} name={i.fix.summary} small effect="change" onPress={() => fix(i)} /></div>}
          </div>
        )}
      </List>
      {flow.dialog}
    </Section>
  );
}
