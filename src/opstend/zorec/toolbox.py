"""Zorec's tools, from OpsTend's MCP server inside this process.

For looking, Zorec gets the same tools as any AI program (see `ai_tools`). Changing
tools are offered to it as buttons for the person: nothing is even prepared until the
person presses one. And it has tools of its own for acting in the app.
"""

from __future__ import annotations

import dataclasses
import json
import re
import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Any
from urllib.parse import urlencode, urlsplit

from mcp import Client, types
from starlette.types import ASGIApp

from opstend.ai_tools import bridge, server
from opstend.ai_tools.catalog import BY_NAME, FOR_ZOREC, Tool
from opstend.api.auth import RANK, Role, Session
from opstend.i18n import tr
from opstend.zorec import which
from opstend.zorec.commands import Kind, classify, decide
from opstend.zorec.page import MARKS, Page, Refused

TARGET = r"(host:[\w.:-]+|container:linux:[\w.-]+:[\w.-]+)"


@dataclass
class Collected:
    """What Zorec's own tools asked for while it worked on one answer."""

    offers: list[dict[str, Any]] = field(default_factory=list)  # title, tool, arguments
    ui: list[dict[str, Any]] = field(default_factory=list)  # see assistant.UiAction
    commands: list[dict[str, str]] = field(default_factory=list)
    # Which application or VM a change is for (`which`).
    question: str = ""
    # The question and what was said before it, newest first: (by the person, text).
    said: list[tuple[bool, str]] = field(default_factory=list)
    alone: set[str] = field(default_factory=set)  # ids a search left alone
    choices: list[dict[str, str]] = field(default_factory=list)  # label, question
    unsaid: bool = False  # a change got no button: the person has to say which one


class Toolbox:
    """The tools for one person's question. Zorec never has more rights than the person.
    It has an administrator's only for an administrator who asks it in the web app; for
    everyone else, and every token and other program, at most an operator's.
    """

    def __init__(
        self,
        app: ASGIApp,
        person: Session,
        record: Callable[..., Any],
        *,
        prepare: Callable[[Tool, dict[str, Any], str], Awaitable[str]] | None = None,
        propose_only: bool = False,
        in_person: bool = False,
        still: Callable[[], Session | None] | None = None,
    ) -> None:
        """`prepare` (for another AI program whose access may prepare changes): a changing
        tool prepares its job at once, and the model reads the real result. `propose_only`
        (for an access that may only look): changing tools only record what a person
        could do; nothing is prepared. `in_person`: the person is signed in to the web app
        and asks there. `still`: their session as it is now, None once it ended.
        """
        self.app = app
        self.is_admin = person.role == Role.ADMIN and not person.ai
        admin = in_person and self.is_admin
        most = Role.ADMIN if admin else min(person.role, Role.OPERATOR, key=RANK.__getitem__)
        self.still = still
        self.session = Session(
            "",
            f"zorec:{person.user}",
            person.name,
            most,
            "",
            0,
            lang=person.lang,
            ai=True,
            host_access=person.host_access,
            application_access=person.application_access,
            zorec_admin=admin,
        )
        # One answer, many tool calls: they are told as one in the recent activity.
        self.note = server.audit_with(record, answer=secrets.token_hex(6))
        self.prepare = prepare
        self.propose_only = propose_only

    def looking(self) -> list[Tool]:
        return [tool for tool in server.allowed(self.session, FOR_ZOREC) if not tool.changes]

    def changing(self, *, human_admin_offer: bool = False) -> list[Tool]:
        if self.propose_only:  # they only record a proposal, so the role does not matter
            return [
                tool
                for tool in FOR_ZOREC
                if tool.changes
                and tool.role != Role.ADMIN
                and not (tool.host_access or tool.application_access)
            ]
        found = [tool for tool in server.allowed(self.session, FOR_ZOREC) if tool.changes]
        if human_admin_offer and self.is_admin:
            found.extend(
                tool
                for tool in FOR_ZOREC
                if tool.changes
                and tool.role == Role.ADMIN
                and not (tool.host_access or tool.application_access)
                and tool not in found
            )
        return found

    def _now(self) -> Session:
        """The session a call runs with: what the person's own has become since."""
        if self.still is None:
            return self.session
        now = self.still()
        if now is None:  # signed out, or the account is gone: nothing may be done
            return dataclasses.replace(self.session, role=Role.AI, zorec_admin=False)
        if RANK[now.role] >= RANK[self.session.role]:
            return self.session
        return dataclasses.replace(self.session, role=now.role, zorec_admin=False)

    def client(self, local: Sequence[server.Local]) -> Client:
        return Client(
            server.build(
                self.app,
                lambda _ctx: self._now(),
                tools=self.looking(),
                local=local,
                note=self.note,
            )
        )


def _own(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
    run: Callable[[dict[str, Any]], Any],
) -> server.Local:
    async def carry_out(arguments: dict[str, Any]) -> Any:
        missing = [n for n in required if not str(arguments.get(n) or "").strip()]
        if missing:
            raise bridge.ToolError(f"missing argument: {missing[0]}")
        try:
            return run(arguments)
        except Refused as exc:
            raise bridge.ToolError(str(exc)) from exc

    schema = {"type": "object", "properties": properties, "required": required}
    return server.Local(
        types.Tool(name=name, description=description, input_schema=schema), carry_out
    )


def _text(value: Any, limit: int) -> str:
    return str(value or "")[:limit]


def offers(toolbox: Toolbox, found: Collected, *, agent: bool = False) -> list[server.Local]:
    """Every changing tool the person may use, as an offer: a button, nothing else. For
    another AI program (`agent`) whose access may prepare changes, the call prepares the
    job at once (`Toolbox.prepare`) and the model reads what really happened; a person
    then approves it. For an access that may only look, it records a proposal.
    """

    def make(tool: Tool) -> server.Local:
        schema = tool.input_schema()
        schema["properties"]["label"] = {
            "type": "string",
            "maxLength": 80,
            "description": "A short text for the button, in the person's language.",
        }

        async def offer(arguments: dict[str, Any]) -> str:
            label = _text(arguments.pop("label", ""), 80)
            now = toolbox._now()  # rights that went while the answer was written count
            lost = toolbox.session.zorec_admin and not now.zorec_admin
            if RANK[now.role] < RANK[toolbox.session.role] and (lost or now.role != Role.OPERATOR):
                raise bridge.ToolError("this person may no longer do that")
            bridge.request_for(tool, arguments)  # says at once what is wrong with them
            if agent and toolbox.prepare is not None:
                return await toolbox.prepare(tool, arguments, label or tool.title)
            if len(found.offers) >= 5:
                raise bridge.ToolError("five buttons are enough for one answer")
            unnamed = "" if agent else await _unnamed(toolbox, found, tool, arguments)
            # An administrator's: OpsTend words the button, the model reads no values.
            admins = toolbox.session.zorec_admin and (
                tool.role == Role.ADMIN or tool.name == "prepare_setting"
            )
            # What an operator may read of the values is all the model gets.
            told = (
                await _checked(toolbox, tool, arguments, at_most=Role.OPERATOR)
                if admins and tool.name == "prepare_setting"
                else ""
            )
            preview = await _checked(toolbox, tool, arguments)
            said = await _bindings(toolbox, tool, arguments)
            preview = "\n".join([*said, *([preview] if preview else [])])
            if admins:
                label = _own_title(tool, arguments)
                preview = "\n".join([tr("Proposed by Zorec"), preview or _arguments(arguments)])
            if unnamed:
                label = f"{unnamed}: {label or tool.title}"[:80]
                asked = tr("You did not name one. Do you mean {name}?", name=unnamed)
                preview = "\n".join([asked, *([preview] if preview else [])])
            entry = {"title": label or tool.title, "tool": tool.name, "arguments": arguments}
            if preview:
                entry["preview"] = preview
            found.offers.append(entry)
            if admins:
                preview = told
            if preview:
                return (
                    "The person now has a button for this, with this preview. Nothing has "
                    "happened yet.\n" + preview
                )
            if agent:
                return (
                    "Recorded as a proposal. Nothing was prepared: this access may only look. "
                    "A person can do it in OpsTend."
                )
            return "The person now has a button for this. Nothing has happened yet."

        own = tool.host_access or tool.application_access
        lead = "" if own else offer_lead(toolbox, agent=agent)
        spec = types.Tool(
            name=tool.name,
            description=lead + tool.description.replace("It does NOT run: ", ""),
            input_schema=schema,
        )
        return server.Local(spec, offer)

    return [make(tool) for tool in toolbox.changing(human_admin_offer=not agent)]


def offer_lead(toolbox: Toolbox, *, agent: bool = False) -> str:
    """What a changing tool's description begins with: what a call of it does."""
    if agent and toolbox.prepare is not None:
        return (
            "Prepares a job now and returns its id, or why it could not be prepared. "
            "The job waits until a person approves it in OpsTend. "
        )
    if agent:
        return "Records what a person could do in OpsTend; prepares nothing. "
    return (
        "Offers the person a button. Only if they press it is a job prepared, "
        "which they then approve. "
    )


def changes(name: str) -> bool:
    """Whether a tool of this name changes something."""
    tool = BY_NAME.get(name)
    return tool is not None and tool.changes


async def targets(toolbox: Toolbox, tool: str) -> list[dict[str, Any]]:
    """The applications or VMs a changing tool can mean, with their catalog words."""
    session = toolbox._now()
    listed = await bridge.call(toolbox.app, session, BY_NAME[which.TARGETS[tool]], {"limit": 500})
    entries = [dict(e) for e in listed["entries"]]
    if which.TARGETS[tool] == "list_applications":
        catalog = await bridge.call(toolbox.app, session, BY_NAME["list_catalog"], {"limit": 500})
        known = {c["id"]: c for c in catalog["entries"]}
        for entry in entries:
            said = known.get(entry.get("adapter"), {})
            entry["title"], entry["category"] = said.get("name"), said.get("category")
    return entries


async def _unnamed(
    toolbox: Toolbox, found: Collected, tool: Tool, arguments: dict[str, Any]
) -> str:
    """The name of what the model chose when the person did not say it, "" when they did.
    One that takes something away is not offered then: the person chooses first."""
    if tool.name not in which.TARGETS:
        return ""
    entries = await targets(toolbox, tool.name)
    chosen = next((e for e in entries if arguments.get("id") in (e.get("id"), e.get("name"))), None)
    if not entries:
        return ""  # its check says what is wrong
    takes = which.takes_away(tool.name, arguments)
    if chosen is not None and (
        chosen["id"] in found.alone or which.named(found.said, chosen["id"], entries, takes)
    ):
        return ""
    # A button for something that is not there could only fail: the person chooses.
    taken = chosen is None or takes
    pick = which.choices if taken else which.others
    mine = chosen["id"] if chosen is not None else ""
    for entry in pick("\n".join(text for _, text in found.said), mine, entries):
        shown, said = which.label(entry, entries)
        choice = {"label": shown, "question": f"{found.question} ({said})"}
        if choice not in found.choices:
            found.choices.append(choice)
    if taken:
        found.unsaid = True
        names = ", ".join(c["label"] for c in found.choices)
        why = (
            f"there is no {str(arguments.get('id'))[:80]!r}"
            if chosen is None
            else "the person did not name which one"
        )
        raise bridge.ToolError(f"No button was made: {why}. Ask which of these they mean: {names}.")
    return str(chosen.get("name") or chosen["id"]) if chosen else ""


def _own_title(tool: Tool, arguments: dict[str, Any]) -> str:
    changes = arguments.get("changes")
    named = ", ".join(changes) if isinstance(changes, dict) else ""
    return _text(f"{tool.title}: {named}" if named else tool.title, 80)


def _arguments(arguments: dict[str, Any]) -> str:
    """What a button without a preview of its own would prepare, value by value."""
    return "\n".join(f"{name}: {_text(value, 200)}" for name, value in arguments.items())


# Tools that choose whose credentials an application gets: their button says it.
BINDING = ("prepare_subscription_binding", "prepare_application_install")


async def _bindings(toolbox: Toolbox, tool: Tool, arguments: dict[str, Any]) -> list[str]:
    """Which entry goes into which application, in OpsTend's words: the button's own text
    is the model's, this is not."""
    chosen = arguments.get("subscriptions")
    if tool.name not in BINDING or not isinstance(chosen, dict) or not chosen:
        return []
    name = str(arguments.get("name") or "")
    if tool.name == "prepare_subscription_binding":
        look = BY_NAME["get_application"]
        found = await bridge.call(toolbox.app, toolbox._now(), look, {"id": arguments["id"]})
        name = str(found.get("workload", found).get("name") or arguments["id"])
    listed = await bridge.call(
        toolbox.app, toolbox._now(), BY_NAME["list_subscriptions"], {"limit": 500}
    )
    names = {s["id"]: s["name"] for s in listed["services"]}
    out = []
    for service, holder in sorted(chosen.items()):
        service_name = names.get(service, str(service))
        kind, _, person = str(holder).partition(":")
        if kind == "person":
            out.append(tr("{application} gets {service} from {person}'s entry.",
                          application=name, service=service_name, person=person))  # fmt: skip
        elif kind == "household":
            out.append(tr("{application} gets {service} from the household's entry.",
                          application=name, service=service_name))  # fmt: skip
        else:
            out.append(tr("{application} keeps the value for {service} that a person typed.",
                          application=name, service=service_name))  # fmt: skip
    return out


async def _checked(
    toolbox: Toolbox, tool: Tool, arguments: dict[str, Any], *, at_most: Role = Role.ADMIN
) -> str:
    """Ask the tool's check whether its button would work: raises `ToolError` with the
    reason when not, so that the model hears it now. The check may name the target as it
    really is (a Proxmox system by its cluster name): the button then uses that."""
    if tool.check is None:
        return ""
    asked = arguments
    if isinstance(arguments.get("subscriptions"), dict):
        # The check runs in the model's session, which may not bind a person's entry. It
        # sees the household's in its place; the person's button is checked as that person.
        asked = {**arguments, "subscriptions": {
            service: "household" if str(holder).startswith("person:") else holder
            for service, holder in arguments["subscriptions"].items()
        }}  # fmt: skip
    session = toolbox._now()
    if RANK[session.role] > RANK[at_most]:
        session = dataclasses.replace(session, role=at_most, zorec_admin=False)
    found = await bridge.call(
        toolbox.app, session, dataclasses.replace(tool, path=tool.check), asked
    )
    if not isinstance(found, dict):
        return ""
    for name in tool.params:
        if name in found and name in arguments and f"{{{name}}}" in tool.path:
            arguments[name] = found[name]
    return str(found.get("effect") or "")[:4000]


def _input(value: Any) -> str:
    """The input of an action as JSON, "" for none."""
    return "" if value in (None, "") else json.dumps(value, ensure_ascii=False)[:8000]


# What the model hears after an action, by its effect; it runs after the answer.
AFTER = {
    "look": "The app does it right after your answer.",
    "draft": "The app fills it in right after your answer. It is not saved: the person checks it.",
    "change": "The app opens the preview or the confirmation right after your answer and stops "
    "there. Nothing is changed; a person decides.",
    "": "The app tries it right after your answer, once the page is open. It refuses what the "
    "page does not hold.",
}


# The elements of the web app the guidance points at, by their ids. A test of the web app
# (web/e2e/zorec-targets.spec.ts) opens the pages and finds each of them.
PAGE_TARGETS: dict[str, str] = json.loads(
    files("opstend.zorec").joinpath("page_targets.json").read_text(encoding="utf-8")
)


def act_on_page(
    found: Collected, page: Page, kinds: tuple[str, ...], may_change: bool, item: dict[str, Any]
) -> str:
    """Note one thing for the app to do (the fields of `assistant.UiAction`), if the page
    holds it and Zorec may do it; what the model hears about it. Raises `Refused` or
    `ToolError` with the reason. The app checks again: it has the page as it is then."""
    kind = item.get("kind")
    if kind not in kinds:
        raise bridge.ToolError("not possible here")
    if len(found.ui) >= 6:
        raise bridge.ToolError("that is enough in the app for one answer")
    target, action = _text(item.get("target"), 200), _text(item.get("action"), 60)
    value, label = item.get("value"), _text(item.get("label"), 120)
    moved = any(u["kind"] == "navigate" for u in found.ui)
    touched = any(u["kind"] in ("invoke", "fill") for u in found.ui)
    says, changes = "Done in the person's app.", False
    if kind == "navigate" and not target.startswith("#/"):
        raise bridge.ToolError("a route begins with #/")
    if kind == "mark":
        page.mark(target, action, moved=moved)
        label, says = _text(item.get("label"), 200), "It is marked right after your answer."
    elif kind == "invoke":
        effect = page.invoke(target, action, may_change=may_change, moved=moved, touched=touched)
        value, says = _input(value), AFTER[effect]
        changes = may_change and effect in ("change", "")
    elif kind in ("fill", "highlight"):
        action = ""
        if kind == "fill":
            page.fill(target)
    found.ui.append(
        {
            "kind": kind,
            "target": target,
            "value": _text(value, 8000),
            "label": label,
            "action": action,
            "changes": changes,
        }
    )
    return says


def app_tools(
    found: Collected,
    kinds: tuple[str, ...],
    *,
    page: Page,
    may_change: bool = False,
    host_guidance: bool = False,
    application_guidance: bool = False,
    admin: bool = False,
) -> list[server.Local]:
    """Zorec acting in the web app: open a page, mark, do what an element offers, draw."""

    def add(kind: str, target: str = "", value: Any = "", label: str = "", action: str = "") -> str:
        item = {"kind": kind, "target": target, "value": value, "label": label, "action": action}
        return act_on_page(found, page, kinds, may_change, item)

    text = {"type": "string"}
    tools = [
        _own(
            "open_page",
            "Open a page of OpsTend.",
            {"route": text, "label": text},
            ["route"],
            lambda a: add("navigate", str(a["route"]), label=_text(a.get("label"), 120)),
        ),
        _own(
            "page_describe",
            "Everything about one element of the open page and what is in it: values, choices, "
            'what it offers. Use an id from the page data, or "page" for the whole page.',
            {"id": text},
            ["id"],
            # As data: the server writes it as JSON, and text in it would be escaped twice.
            lambda a: json.loads(page.describe(str(a["id"]))),
        ),
        _own(
            "page_mark",
            "Show the person an element of the page: use it when they ask where something is or "
            'where to set it. The mark stays until they leave the page. For "show me the field": '
            'find its id in the page data, then call with {"id": <that id>, "kind": "important"}.',
            {
                "id": text,
                "kind": {"type": "string", "enum": list(MARKS)},
                "why": {**text, "description": "One short sentence, in the person's language."},
            },
            ["id", "kind"],
            lambda a: add(
                "mark", str(a["id"]), label=str(a.get("why") or ""), action=str(a["kind"])
            ),
        ),
        _own(
            "page_invoke",
            "Do what an element of the page offers: open a tab, fill in a field, press a button. "
            "Use only an id and an action from the page data, and fill in only what the person gave "
            "you, never an example. Filling in saves nothing; a change ends at its preview. What "
            'is for a person only is refused. For "put this in the field": call with '
            '{"id": <the id of the field>, "action": <its action in `can` that is a draft, such '
            'as "set" or "select">, "input": <what the person said>}.',
            {
                "id": text,
                "action": text,
                "input": {
                    "description": "What to fill in or choose, for an action that takes something: "
                    "a text, a number, true or false, or one of the element's choices."
                },
            },
            ["id", "action"],
            lambda a: add("invoke", str(a["id"]), a.get("input"), action=str(a["action"])),
        ),
        _own(
            "show_diagram",
            "Draw a diagram beside the chat, written in PlantUML.",
            {"plantuml": text, "label": text},
            ["plantuml"],
            lambda a: add(
                "diagram", value=_text(a["plantuml"], 8000), label=_text(a.get("label"), 120)
            ),
        ),
    ]

    def subscriptions_page(args: dict[str, Any]) -> str:
        what = str(args["what"])
        mine = args.get("whose") == "mine"
        if what not in ("entry", "new_service", "password_manager"):
            raise bridge.ToolError("what is entry, new_service or password_manager")
        if not admin and not (what == "entry" and mine):
            raise bridge.ToolError(
                "only an administrator does this; a person's own entry is on My subscriptions"
            )
        add("navigate", "#/subscriptions/mine" if mine and what == "entry" else "#/subscriptions")
        service = str(args.get("service") or "")
        if what == "entry" and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", service):
            # A service without an entry is behind "Show more": the search brings it forward.
            add("invoke", PAGE_TARGETS["subscriptions.search"], service, action="set")
            add("highlight", PAGE_TARGETS["subscriptions.service"].format(name=service))
        elif what != "entry":
            add("highlight", PAGE_TARGETS[f"subscriptions.{what}"])
        return {
            "entry": "Tell the person to open the service and set or remove the values there.",
            "new_service": "Tell the person to press Add a service and fill in the form.",
            "password_manager": "Tell the person to enter the sign-in of OpsTend's own account "
            "there and to press Connect as a job.",
        }[what] + " Never ask for a password or key here."

    tools.append(
        _own(
            "guide_subscriptions",
            "Open the page Subscriptions where a person does what you cannot: set or remove "
            "an entry (their own with whose=mine), add a service of the fleet's own, or connect "
            "the password manager.",
            {
                "what": {"type": "string", "enum": ["entry", "new_service", "password_manager"]},
                "service": text,
                "whose": {"type": "string", "enum": ["household", "mine"]},
            },
            ["what"],
            subscriptions_page,
        )
    )
    if application_guidance:

        def application_id(value: Any) -> str:
            found_id = str(value)
            if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,100}", found_id):
                raise bridge.ToolError("use an exact application or catalog ID")
            return found_id

        def suggest_application_settings(args: dict[str, Any]) -> str:
            app = application_id(args["id"])
            fields = args["settings"]
            if not isinstance(fields, dict) or not 1 <= len(fields) <= 3:
                raise bridge.ToolError("give one to three editable non-secret settings")
            edits = []
            for key, value in fields.items():
                if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", key):
                    raise bridge.ToolError("use names from the application's adapter settings")
                if isinstance(value, bool):
                    shown = str(value).lower()
                elif isinstance(value, (int, float, str)):
                    shown = str(value)
                else:
                    raise bridge.ToolError("use a string, number or boolean")
                if len(shown) > 512 or any(ord(char) < 32 for char in shown):
                    raise bridge.ToolError("enter longer or multiline values in the form")
                edits.append((PAGE_TARGETS["application.setting"].format(name=key), shown))
            add("navigate", f"#/apps/{app}")
            for key, value in edits:
                add("fill", key, value)
            return "The values are offered in the application form. Read back the job only after the person applies changes."

        def install_application(args: dict[str, Any]) -> str:
            adapter = args.get("adapter")
            repository = args.get("repository")
            if adapter and repository:
                raise bridge.ToolError("choose a catalog adapter or a repository")
            if adapter:
                return add("navigate", f"#/apps/install/{application_id(adapter)}")
            if not repository:
                return add("navigate", "#/apps?filter=available")
            value = str(repository)
            try:
                parsed = urlsplit(value)
                if (
                    len(value) > 400
                    or any(char.isspace() for char in value)
                    or parsed.scheme != "https"
                    or parsed.netloc.lower() != "github.com"
                    or parsed.query
                    or parsed.fragment
                    or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?", parsed.path)
                    or any(part in {".", ".."} for part in parsed.path.split("/"))
                ):
                    raise ValueError
            except ValueError as exc:
                raise bridge.ToolError(
                    "use the public HTTPS address of a GitHub repository"
                ) from exc
            return add("navigate", "#/apps/new?" + urlencode({"repo": value}))

        def manage_application(args: dict[str, Any]) -> str:
            app_id = application_id(args["id"])
            section = args.get("section")
            sections = {
                name: PAGE_TARGETS[f"application.{name}"].format(app=app_id)
                for name in ("settings", "backups", "jobs")
            }
            if section is not None and (not isinstance(section, str) or section not in sections):
                raise bridge.ToolError("choose settings, backups, or jobs")
            if section and len(found.ui) > 4:
                raise bridge.ToolError("that is enough in the app for one answer")
            result = add("navigate", f"#/apps/{app_id}")
            if section:
                add("highlight", sections[section])
            return result

        tools += [
            _own(
                "guide_application_settings",
                "Fill one to three non-secret settings of a running application. Use the exact "
                "application ID and editable settings from get_application. The person reviews "
                "the values and prepares the change in the form.",
                {"id": text, "settings": {"type": "object"}},
                ["id", "settings"],
                suggest_application_settings,
            ),
            _own(
                "guide_install_application",
                "Open an install form for an exact ID from list_catalog, or prefill the "
                "add-software form with the public GitHub repository the person supplied. "
                "Without either, open the catalog and ask what the person needs.",
                {"adapter": text, "repository": text},
                [],
                install_application,
            ),
            _own(
                "guide_manage_application",
                "Open an installed application using its exact ID from list_applications. "
                "Optionally point to its settings, backups or jobs. The person uses the "
                "existing form and preview. Ask for clarification if the ID is ambiguous.",
                {
                    "id": text,
                    "section": {"type": "string", "enum": ["settings", "backups", "jobs"]},
                },
                ["id"],
                manage_application,
            ),
        ]
    if host_guidance:

        def identity_provider(_: dict[str, Any]) -> str:
            add("navigate", "#/settings?tab=users")
            return add("highlight", PAGE_TARGETS["identity.import"])

        def add_host(args: dict[str, Any]) -> str:
            query = {
                name: _text(args[name], 253)
                for name in ("address", "hostname", "user", "name")
                if args.get(name)
            }
            query["where"] = "external" if args.get("external") is True else "lan"
            return add("navigate", "#/infra/add?" + urlencode(query))

        def cluster_host(args: dict[str, Any]) -> str:
            operation = args["operation"]
            if operation not in {"edit", "remove"}:
                raise bridge.ToolError("operation must be edit or remove")
            query = {"node": _text(args["node"], 128), "operation": operation}
            if operation == "edit":
                if args.get("name"):
                    query["name"] = _text(args["name"], 39)
                if isinstance(args.get("controller"), bool):
                    query["controller"] = str(args["controller"]).lower()
            return add("navigate", "#/cluster?" + urlencode(query))

        tools += [
            _own(
                "guide_identity_provider",
                "Open identity provider sign-in settings for an administrator and point to importing "
                "the identity service plan. Ask them to use the protected form for credentials and role mappings.",
                {},
                [],
                identity_provider,
            ),
            _own(
                "guide_add_host",
                "Open the add-host wizard and prefill public details supplied by the user. "
                "Tell the user to confirm the SSH fingerprint and enter credentials in the form.",
                {
                    "address": text,
                    "hostname": text,
                    "user": text,
                    "name": text,
                    "external": {"type": "boolean"},
                },
                [],
                add_host,
            ),
            _own(
                "guide_edit_or_remove_host",
                "Open the edit or removal dialog for an existing cluster node. Use its "
                "exact ID from fleet data or the cluster tools. The administrator checks "
                "the details and confirms in the dialog.",
                {
                    "node": text,
                    "operation": {"type": "string", "enum": ["edit", "remove"]},
                    "name": text,
                    "controller": {"type": "boolean"},
                },
                ["node", "operation"],
                cluster_host,
            ),
        ]
    return tools


def command_tool(
    found: Collected, run_mode: str, kill_switch: bool, may_change: bool
) -> server.Local:
    """A shell command, judged by the same rules as before (see `commands`). Whether it
    runs at once or after a click is decided by the settings, never by the model.
    """

    def propose(a: dict[str, Any]) -> str:
        target, command = str(a["target"]), str(a["command"]).strip()
        if not re.fullmatch(TARGET, target):
            raise bridge.ToolError(
                "target is host:<host id> or container:<host id>:<container name>"
            )
        kind = classify(command)
        if not may_change and kind == Kind.CHANGE:
            raise bridge.ToolError("this is read-only mode: only commands that look")
        if len(found.commands) >= 6:
            raise bridge.ToolError("that is enough commands for one step")
        decision = decide(run_mode, kind, kill_switch)
        found.commands.append(
            {
                "target": target,
                "command": command[:1000],
                "why": _text(a.get("why"), 200),
                "kind": kind.value,
                "decision": decision.value,
            }
        )
        return (
            f"The command is {decision.value}. You will see its output in the next message; "
            "give no verdict before that."
        )

    text = {"type": "string"}
    return _own(
        "propose_command",
        "Propose one shell command to find something out or to fix it. It is run only as "
        "the settings allow; its output comes back to you in the next message.",
        {"target": text, "command": text, "why": text},
        ["target", "command"],
        propose,
    )
