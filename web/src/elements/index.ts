// What pages may import from the element system.
export { Inside, Page, useHold, usePage } from "./Page";
export { useElement, type ElementProps } from "./useElement";
export { PageLoading, type PageView } from "./view";
export { Waits, useTurns } from "./turns";
export type * from "./types";
export { act, pageContext, type Did, type Wanted } from "./zorec";
// parts: they show something
export { Dialog } from "./parts/Dialog";
export { BigFact, Fact, Facts, Meter } from "./parts/Fact";
export { Groups } from "./parts/Groups";
export { LeaveQuestion } from "./parts/LeaveQuestion";
export { List } from "./parts/List";
export { Row } from "./parts/Row";
export { SaveBand } from "./parts/SaveBand";
export { Section } from "./parts/Section";
export { State, type Tone } from "./parts/State";
export { Table, type Column } from "./parts/Table";
export { Text } from "./parts/Text";
// controls: they do something
export { Button } from "./controls/Button";
export { Choice, type Option } from "./controls/Choice";
export { Field } from "./controls/Field";
export { FilePick } from "./controls/FilePick";
export { Link } from "./controls/Link";
export { NavLink } from "./controls/NavLink";
export { Setting } from "./controls/Setting";
export { Switch } from "./controls/Switch";
export { ZorecButton } from "./controls/ZorecButton";
export { Tabs, type TabItem } from "./controls/Tabs";
