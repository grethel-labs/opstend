// Pages an application brings into the web app (panel v1.1, docs/reference/panels.md).
// One renderer for every service: only the fixed section types and formats, every text
// as plain text, no markup or scripts of the service, and no address from it except a
// publication of the same application. Every part is an element: panel/<page>/<section>/….
import { useCallback, useState } from "react";
import { api, type Job } from "../api";
import { Button, Dialog, Fact, Facts, Link, Section, Text, useHold, type ActionResult } from "../elements";
import { useT } from "../lib";
import { distinct, Problem, useAgreed, useMay, useSettled, useShow, useSource, type Turn } from "./panel/common";
import { Drawn } from "./panel/Drawn";
import { FormSection, SchemaForm } from "./panel/Form";
import { Rows, useRows, type Row } from "./panel/Table";
import type { Panel, PanelPage, RowAction, Schema, Section as Said, Start } from "./panel/types";
import { Loading } from "./Loading";

export { PanelResult } from "./panel/Result";
export type { Panel, PanelPage } from "./panel/types";

/** What pressing a button of a panel does: ask for the input first, or prepare the job. */
type Press = (action: string, given: Record<string, unknown>) =>
  { effect: "look"; onPress: () => unknown } | { effect: "change"; onPress: () => Promise<ActionResult> };

function FactsSection({ workload, id, title, section, shown, onSettled }: Turn & { workload: string; id: string; title: string; section: Extract<Said, { type: "facts" }> }) {
  const show = useShow();
  const agreed = useAgreed();
  const { data, error } = useSource<Record<string, unknown>>(workload, section.source);
  const values = data && typeof data.data === "object" && data.data !== null && !Array.isArray(data.data) ? data.data : null;
  const keys = distinct(section.items, (item) => item.key);
  useSettled(data !== null || error !== null, onSettled);
  if (!shown) return null;
  return (
    <Section id={`panel/${id}`} name={section.title || title} title={section.title}>
      {error ? <Problem id={`panel/${id}`} text={error} /> : !data ? <Loading /> : !values ? <Problem id={`panel/${id}`} text={agreed} /> : (
        <Facts>
          {section.items.map((i) => <Fact key={keys.get(i)} id={`panel/${id}/${keys.get(i)}`} name={i.label} value={show(values[i.key], i.format)} />)}
        </Facts>
      )}
    </Section>
  );
}

function TableSection({ workload, id, title, section, actions, press, shown, onSettled }: Turn & {
  workload: string; id: string; title: string; section: Extract<Said, { type: "table" }>; actions: Panel["actions"]; press: Press;
}) {
  const may = useMay();
  const { rows, problem } = useRows(workload, section.source);
  const name = section.title || title;
  const onRow = (b: RowAction, row: Row) => press(b.action, Object.fromEntries(Object.entries(b.args).map(([field, column]) => [field, row[column]])));
  useSettled(rows !== null || problem !== null, onSettled);
  if (!shown) return null;
  return (
    <Section id={`panel-box/${id}`} name={name} title={section.title} flush>
      {section.draw && rows && <Drawn section={section} name={name} rows={rows} />}
      <Rows id={`panel/${id}`} name={name} rows={rows} problem={problem} keyed={section.key} columns={section.columns}
        buttons={section.row_actions.filter((r) => may(actions[r.action]))} onRow={onRow} />
    </Section>
  );
}

/** The sections of a page, drawn from the top down as their data comes: a section appears
 * once all above it have theirs, so nothing that is drawn moves (`Turn`). */
function Sections({ workload, panel, page, start, press }: { workload: string; panel: Panel; page: PanelPage; start: Start; press: Press }) {
  const t = useT();
  const may = useMay();
  const [settled, setSettled] = useState<ReadonlySet<string>>(new Set());
  const settle = useCallback((own: string) => setSettled((before) => (before.has(own) ? before : new Set(before).add(own))), []);
  const [onSettled] = useState(() => page.sections.map((section, place) => () => settle(section.id ?? String(place + 1))));
  let above = true; // everything above has its data
  const drawn = page.sections.map((section, place) => {
    const own = section.id ?? String(place + 1);
    const turn = { shown: above, onSettled: onSettled[place] };
    const waits = section.type === "facts" || section.type === "table" || section.type === "form";
    above = above && (!waits || settled.has(own));
    const common = { workload, id: `${page.id}/${own}`, title: page.title };
    const id = `panel/${page.id}/${own}`;
    if (section.type === "facts") return <FactsSection key={own} {...common} {...turn} section={section} />;
    if (section.type === "table") return <TableSection key={own} {...common} {...turn} section={section} actions={panel.actions} press={press} />;
    if (section.type === "form") return <FormSection key={own} {...common} {...turn} section={section} info={panel.actions[section.submit]} start={start} />;
    if (!turn.shown) return null;
    if (section.type === "actions") {
      const buttons = section.actions.filter((b) => may(panel.actions[b.action]));
      if (buttons.length === 0) return null;
      const named = distinct(buttons, (b) => b.action);
      return (
        <Section key={own} id={id} name={section.title || page.title} title={section.title}>
          <div className="row bare wrap">
            {buttons.map((b) => <Button key={named.get(b)} id={`${id}/${named.get(b)}`} name={b.label} {...press(b.action, {})} />)}
          </div>
        </Section>
      );
    }
    if (section.type === "link") {
      const closed = t("Its own interface opens here once one of its ports is published.");
      return (
        <Section key={own} id={id} name={section.title || section.label} title={section.title}>
          {section.url
            ? <Link id={`${id}/open`} name={section.label} href={section.url} look="plain" />
            : <Text id={`${id}/closed`} name={closed} quiet><p className="small">{closed}</p></Text>}
        </Section>
      );
    }
    return null;
  });
  // Neither a person nor Zorec is told the page is ready while a part of it is still to come.
  useHold(!above);
  return <>{drawn}</>;
}

/** The pages of an application's panel: one tab each on the application's page. */
export function PanelView({ workload, panel, page, start }: { workload: string; panel: Panel; page: PanelPage; start: Start }) {
  const t = useT();
  const [asking, setAsking] = useState<{ action: string; values: Record<string, unknown> } | null>(null);
  const run = (action: string, given: Record<string, unknown>) =>
    start(() => api.post<Job>(`/api/workloads/${encodeURIComponent(workload)}/panel/actions/${encodeURIComponent(action)}`, { input: given }));
  // A button asks for the action's input first, unless the row gives all it needs.
  const press: Press = (action, given) => {
    const schema = panel.actions[action]?.input;
    const fields = Object.keys(schema?.properties ?? {});
    return fields.every((f) => f in given)
      ? { effect: "change", onPress: () => run(action, given) }
      : { effect: "look", onPress: () => setAsking({ action, values: { ...defaults(schema), ...given } }) };
  };
  const info = asking ? panel.actions[asking.action] : undefined;
  const ask = `panel-ask/${page.id}`;
  return (
    <div className="grid" data-testid={`panel-page-${page.id}`}>
      {/* By the page: another tab starts again from the top, with its own data. */}
      <Sections key={page.id} workload={workload} panel={panel} page={page} start={start} press={press} />
      <Dialog id={ask} name={info?.label ?? ""} open={asking !== null} onClose={() => setAsking(null)}
        footer={<>
          <Button id={`${ask}/cancel`} name={t("Cancel")} effect="look" onPress={() => setAsking(null)} />
          <Button id={`${ask}/preview`} name={t("Create preview")} look="primary" effect="change" onPress={async () => {
            if (!asking) return { ok: false, reason: t("That did not work") };
            setAsking(null);
            return run(asking.action, asking.values);
          }} />
        </>}>
        {asking && info && <SchemaForm id={`${ask}/fields`} schema={info.input ?? {}} values={asking.values} onChange={(values) => setAsking({ ...asking, values })} />}
      </Dialog>
    </div>
  );
}

function defaults(schema: Schema | null | undefined) {
  return Object.fromEntries(Object.entries(schema?.properties ?? {}).filter(([, s]) => s.default !== undefined).map(([k, s]) => [k, s.default]));
}
