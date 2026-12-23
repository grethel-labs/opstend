"""Panels: pages an application brings into the web app (panel v1.1).

An adapter may describe pages with sections of fixed types: `facts`, `table`, `form`,
`actions` and `link`. Since 1.1 a table may be drawn as a flow or a timeline (`draw`), and
a section may name itself (`id`). Both are fields an earlier OpsTend skips when it reads a
stored adapter: it shows the plain table. OpsTend renders them in its own look and languages; it never runs
code or markup of the service. Their data comes from the adapter's `read` actions,
commands in the service's container that print JSON; what they change runs as a job
(`opstend.workloads.panel_run`). The standard for service builders is
`docs/reference/panels.md`; `opstend panel check <adapter.yaml>` checks a panel.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field, ValidationError

from opstend.core.models import Model
from opstend.refusals import plain

if TYPE_CHECKING:
    from opstend.workloads.catalog import Adapter, ControlAction

ID = r"^[a-z0-9][a-z0-9-]{0,30}$"
KEY = r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$"
Format = Literal["text", "bool", "number", "datetime", "bytes", "list"]
FORMAT = (
    "How the value is shown: `text` (default), `bool`, `number`, `datetime` (ISO 8601), "
    "`bytes` or `list` (a list of strings)"
)
TITLE = "A heading above the section, in English"
# In a node's feature list: it reads the keys of panel 1.1.
FEATURE = "panel-1-1"
# The release that brought panel 1.1.
SINCE_1_1 = "1.121.0"
SECTION_ID = (
    "Names the section in links and for Zorec (panel 1.1); without one, its place on "
    "the page counts (1, 2, …)"
)


class Item(Model):
    """One value of a `facts` section."""

    key: str = Field(pattern=KEY, description="The key of the value in the source's object")
    label: str = Field(min_length=1, max_length=80, description="What it is, in English")
    format: Format = Field(default="text", description=FORMAT)


class Column(Model):
    """One column of a `table` section."""

    key: str = Field(pattern=KEY, description="The key of the value in each row's object")
    label: str = Field(min_length=1, max_length=80, description="The column's heading, in English")
    format: Format = Field(default="text", description=FORMAT)


class RowAction(Model):
    """A button on each row of a table."""

    action: str = Field(pattern=ID, description="A changing action of the adapter")
    label: str = Field(min_length=1, max_length=80, description="The button, in English")
    args: dict[str, str] = Field(
        default_factory=dict,
        max_length=20,
        description="Input field of the action ← column of the row it takes its value from",
    )


class Button(Model):
    """A button of an `actions` section."""

    action: str = Field(pattern=ID, description="A changing action of the adapter")
    label: str = Field(min_length=1, max_length=80, description="The button, in English")


class Part(Model):
    """What every section has."""

    id: str | None = Field(
        default=None, pattern=ID, description=SECTION_ID, exclude_if=lambda v: v is None
    )


class Facts(Part):
    """Values with labels, read from one object."""

    type: Literal["facts"] = Field(description="`facts`")
    title: str = Field(default="", max_length=80, description=TITLE)
    source: str = Field(pattern=ID, description="A read action whose data is an object")
    items: list[Item] = Field(min_length=1, max_length=40, description="The values shown")


class Table(Part):
    """Rows read from a list of objects, with buttons per row."""

    type: Literal["table"] = Field(description="`table`")
    title: str = Field(default="", max_length=80, description=TITLE)
    source: str = Field(pattern=ID, description="A read action whose data is a list of objects")
    key: str = Field(pattern=KEY, description="The key that tells the rows apart")
    columns: list[Column] = Field(min_length=1, max_length=12, description="The columns shown")
    row_actions: list[RowAction] = Field(
        default_factory=list, max_length=6, description="Buttons on every row"
    )
    draw: Literal["flow", "timeline"] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="Draw the rows above the table (panel 1.1): `flow`, stations in the order "
        "of the list, or `timeline`, what happened with the newest first",
    )
    name: str | None = Field(
        default=None,
        pattern=KEY,
        exclude_if=lambda v: v is None,
        description="With `draw`: the column that names each station",
    )
    note: str | None = Field(
        default=None,
        pattern=KEY,
        exclude_if=lambda v: v is None,
        description="With `draw`: a column with a few words beside the name",
    )
    by: str | None = Field(
        default=None,
        pattern=KEY,
        exclude_if=lambda v: v is None,
        description="With `draw`: in a flow, a column with what is said on the way there; in a "
        "timeline, a column that says `person` where a person did it",
    )
    when: str | None = Field(
        default=None,
        pattern=KEY,
        exclude_if=lambda v: v is None,
        description="With `draw: timeline`: the column with the time (ISO 8601)",
    )


class Form(Part):
    """Fields from the input schema of `submit`, filled with the current values."""

    type: Literal["form"] = Field(description="`form`")
    title: str = Field(default="", max_length=80, description=TITLE)
    source: str | None = Field(
        default=None, pattern=ID, description="A read action whose object fills the fields"
    )
    submit: str = Field(pattern=ID, description="The changing action that takes the values")


class Actions(Part):
    """Buttons for changing actions; each asks for its input first."""

    type: Literal["actions"] = Field(description="`actions`")
    title: str = Field(default="", max_length=80, description=TITLE)
    actions: list[Button] = Field(min_length=1, max_length=12, description="The buttons")


class Link(Part):
    """The service's own interface, only through a publication of this application."""

    type: Literal["link"] = Field(description="`link`")
    title: str = Field(default="", max_length=80, description=TITLE)
    label: str = Field(min_length=1, max_length=80, description="The link's text, in English")
    service: str = Field(min_length=1, max_length=60, description="The service that answers")
    port: int = Field(ge=1, le=65535, description="Its container port")


Section = Annotated[Facts | Table | Form | Actions | Link, Field(discriminator="type")]


class Page(Model):
    """One page of the panel: a tab on the application's page."""

    id: str = Field(pattern=ID, description="Lowercase letters, digits and dashes")
    title: str = Field(min_length=1, max_length=40, description="The tab, in English")
    sections: list[Section] = Field(
        min_length=1, max_length=20, description="What the page shows, from top to bottom"
    )


class Panel(Model):
    """Pages the application brings into OpsTend's web app (panel v1.1)."""

    texts: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description="Translations: language (`de`, `fr`, `it`, `es`) → English text → text. "
        "Missing texts are shown in English; other languages are ignored.",
    )
    pages: list[Page] = Field(min_length=1, max_length=12, description="The pages, as tabs")


# -- checks -------------------------------------------------------------------------------


def validate(adapter: Adapter, found: Panel | None = None) -> list[str]:
    """What is wrong with the adapter's panel (or `found`), one sentence each."""
    shown = found if found is not None else adapter.panel
    if shown is None:
        return []
    actions = {a.id: a for a in adapter.actions}
    ports = {s.name: {p.container for p in s.ports} for s in adapter.services}
    problems: list[str] = []
    seen: set[str] = set()
    for page in shown.pages:
        if page.id in seen:
            problems.append(f"the page id {page.id} is used twice")
        seen.add(page.id)
        named: set[str] = set()
        for number, section in enumerate(page.sections, 1):
            where = f"page {page.id}, section {number} ({section.type})"
            own = section.id or str(number)
            if own in named:
                problems.append(f"{where}: the section id {own} is used twice")
            named.add(own)

            def known(action_id: str, where: str = where) -> ControlAction | None:
                found = actions.get(action_id)
                if found is None:
                    problems.append(f"{where}: names the unknown action {action_id}")
                return found

            def reads(action_id: str | None, where: str = where) -> None:
                if action_id is not None and (a := known(action_id)) and not a.read:
                    problems.append(
                        f"{where}: {action_id} is not a read action (read: true); "
                        "a source only reads"
                    )

            def changes(action_id: str, where: str = where) -> ControlAction | None:
                a = known(action_id)
                if a is not None and a.read:
                    problems.append(
                        f"{where}: {action_id} only reads; a button runs a changing action"
                    )
                return a

            if isinstance(section, Facts):
                reads(section.source)
            elif isinstance(section, Table):
                reads(section.source)
                columns = {c.key for c in section.columns} | {section.key}
                problems.extend(f"{where}: {said}" for said in _drawing(section, columns))
                for row in section.row_actions:
                    action = changes(row.action)
                    fields = set((action.input or {}).get("properties") or {}) if action else set()
                    for field, column in row.args.items():
                        if column not in columns:
                            problems.append(
                                f"{where}: the row action {row.action} takes {field} from "
                                f"{column}, which is not a column"
                            )
                        if action is not None and field not in fields:
                            problems.append(
                                f"{where}: the action {row.action} has no input field {field}"
                            )
            elif isinstance(section, Form):
                reads(section.source)
                action = changes(section.submit)
                if action is not None and action.input is None:
                    problems.append(f"{where}: the action {section.submit} has no input schema")
            elif isinstance(section, Actions):
                for button in section.actions:
                    changes(button.action)
            elif section.service not in ports:
                problems.append(f"{where}: the adapter has no service {section.service}")
            elif section.port not in ports[section.service]:
                problems.append(
                    f"{where}: the service {section.service} has no port {section.port}"
                )
    return problems


def _drawing(section: Table, columns: set[str]) -> list[str]:
    """What is wrong with how a table is drawn."""
    said = {k: getattr(section, k) for k in ("name", "note", "by", "when")}
    if section.draw is None:
        return [f"{k} needs draw: flow or timeline" for k, v in said.items() if v is not None]
    problems = [] if section.name else ["draw needs name, the column that names a station"]
    if section.draw == "timeline" and not section.when:
        problems.append("draw: timeline needs when, the column with the time")
    if section.draw == "flow" and section.when:
        problems.append("when belongs to draw: timeline")
    problems += [
        f"{k} is {v}, which is not a column"
        for k, v in said.items()
        if v is not None and v not in columns
    ]
    return problems


def since(found: Panel) -> str | None:
    """The first OpsTend that reads this panel as it is written, when not every one does."""
    sections = [s for page in found.pages for s in page.sections]
    new = any(s.id or (isinstance(s, Table) and s.draw) for s in sections)
    return SINCE_1_1 if new else None


def check_file(path: Path) -> list[str]:
    """Problems of the panel of an adapter file, one line each (`opstend panel check`)."""
    import yaml

    from opstend.workloads.catalog import Adapter

    # The messages never repeat the path: what a person typed stays out of the output.
    try:
        data = yaml.safe_load(path.read_text())
    except OSError as exc:
        return [f"the file cannot be read: {exc.strerror or type(exc).__name__}"]
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        return [f"the file is not YAML: {' '.join(str(exc).split())}"]
    if not isinstance(data, dict):
        return ["not an adapter (a YAML mapping)"]
    if not data.get("panel"):
        return ["the adapter has no panel"]
    rest = {k: v for k, v in data.items() if k != "panel"}
    problems: list[str] = []
    try:
        adapter = Adapter.model_validate(rest)
    except ValidationError as exc:
        problems += [_said(e) for e in exc.errors()]
        adapter = None
    try:
        found = Panel.model_validate(data["panel"])
    except ValidationError as exc:
        return problems + [_said(e, "panel") for e in exc.errors()]
    if adapter is not None:
        problems += validate(adapter, found)
    return problems


def needs(path: Path) -> str | None:
    """`since` of the panel of an adapter file that `check_file` found valid."""
    import yaml

    return since(Panel.model_validate(yaml.safe_load(path.read_text())["panel"]))


def _said(error: Any, prefix: str = "") -> str:
    where = ".".join(str(p) for p in (prefix, *error["loc"]) if p != "")
    return f"{where}: {plain(error['msg'])}" if where else plain(error["msg"])


# -- what the web app gets ------------------------------------------------------------------


def view(adapter: Adapter, lang: str) -> dict[str, Any]:
    """The panel in the reader's language, with what the web app must know of each action
    it uses (never its command). Texts without a translation stay English."""
    shown = adapter.panel
    if shown is None:
        return {"pages": [], "actions": {}}
    from opstend.i18n import languages

    # English is the source; a language OpsTend does not have is never used.
    words = shown.texts.get(lang, {}) if lang != "en" and lang in languages() else {}

    def t(text: str) -> str:
        return words.get(text, text)

    pages = []
    used: set[str] = set()
    for page in shown.pages:
        sections = []
        for section in page.sections:
            out = section.model_dump(mode="json")
            out["title"] = t(section.title) if section.title else ""
            if isinstance(section, Facts):
                out["items"] = [{**i, "label": t(i["label"])} for i in out["items"]]
                used.add(section.source)
            elif isinstance(section, Table):
                out["columns"] = [{**c, "label": t(c["label"])} for c in out["columns"]]
                out["row_actions"] = [{**r, "label": t(r["label"])} for r in out["row_actions"]]
                used.update([section.source, *(r.action for r in section.row_actions)])
            elif isinstance(section, Form):
                used.update(x for x in (section.source, section.submit) if x)
            elif isinstance(section, Actions):
                out["actions"] = [{**b, "label": t(b["label"])} for b in out["actions"]]
                used.update(b.action for b in section.actions)
            else:
                out["label"] = t(section.label)
            sections.append(out)
        pages.append({"id": page.id, "title": t(page.title), "sections": sections})
    actions = {
        a.id: {
            "label": t(a.label),
            "read": a.read,
            "role": "viewer" if a.read else a.role,
            "preview": a.preview,
            "input": _schema_texts(a.input, t) if a.input is not None else None,
        }
        for a in adapter.actions
        if a.id in used
    }
    return {"pages": pages, "actions": actions}


def _schema_texts(schema: Any, t: Any) -> Any:
    """A JSON Schema with its `title` and `description` texts translated."""
    if isinstance(schema, list):
        return [_schema_texts(x, t) for x in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        k: t(v) if k in ("title", "description") and isinstance(v, str) else _schema_texts(v, t)
        for k, v in schema.items()
    }


def schema() -> dict[str, Any]:
    """The JSON Schema (2020-12) of the `panel:` section, published for service builders."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://raw.githubusercontent.com/grethel-labs/opstend/main/docs/reference/panel.schema.json",
        **Panel.model_json_schema(),
    }
