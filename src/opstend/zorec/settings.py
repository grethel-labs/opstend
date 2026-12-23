"""Zorec's AI settings and permissions.

OpsTend works fully without AI: inventory, scans, updates, self-healing within the
policy and Zorec's rule-based answers need no model. A model adds free-form answers,
guidance on pages, drafted adapters and help in consoles.

Permissions are explicit capabilities. Each one names the functions it adds, so the
settings page can show what appears or disappears before anything is saved.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol

from pydantic import Field, model_validator

from opstend.core.models import Model
from opstend.i18n import tr
from opstend.zorec.providers import ProviderConfig

# Whether the model may read what is typed into fields that are not secret. A key of its own
# in the store, not a field of `AISettings`: those are saved directly, this only by its job.
SHARE_TYPED = "zorec.share_typed"


class Capability(StrEnum):
    ANSWER = "answer"  # answer free-form questions from fleet data
    EXTERNAL = "external"  # send fleet data to a provider outside your network
    GUIDE = "guide"  # navigate, highlight, fill in forms, draw diagrams
    PROPOSE = "propose"  # prepare changes as jobs for approval
    RUN = "run"  # start jobs on its own where the policy allows automation
    CONSOLE = "console"  # run commands in a console when asked with @zorec
    ADAPTERS = "adapters"  # draft adapters from repositories and test them in sandboxes
    TRIAGE = "triage"  # explain new incidents and findings in the background
    EXECUTE = "execute"  # run shell commands on hosts and containers from the chat
    AGENTS = "agents"  # answer other AI programs (MCP ask_zorec, A2A) with an AI access


DEFAULT_CAPABILITIES: dict[str, bool] = {
    Capability.ANSWER: True,
    Capability.EXTERNAL: False,
    Capability.GUIDE: True,
    Capability.PROPOSE: True,
    Capability.RUN: False,
    Capability.CONSOLE: False,
    Capability.ADAPTERS: True,
    Capability.TRIAGE: False,
    Capability.EXECUTE: False,
    Capability.AGENTS: True,
}

# Answering other AI programs was on before it became a permission of its own.
ADDED_LATER = (Capability.AGENTS,)

REQUIRES: dict[str, list[str]] = {
    Capability.RUN: [Capability.PROPOSE],
    Capability.CONSOLE: [Capability.ANSWER],
    Capability.ADAPTERS: [Capability.PROPOSE],
    Capability.TRIAGE: [Capability.ANSWER],
    Capability.GUIDE: [Capability.ANSWER],
    Capability.EXECUTE: [Capability.ANSWER],
}


def catalog() -> dict[str, Any]:
    """What works without AI, and what each permission adds (rendered per request)."""
    return {
        "baseline": [
            tr("Inventory of hosts, VMs, containers and the network"),
            tr("Security scans, prioritization and hardening checks"),
            tr("Updates in maintenance windows and coordinated rollouts"),
            tr("Self-healing and failover within the automation policy"),
            tr("Network insights and path explanations"),
            tr("Applications from the curated catalog with sandboxes"),
            tr(
                "Zorec answers common questions with rules (incidents, updates, where something runs)"
            ),
        ],
        "capabilities": [
            {
                "id": Capability.ANSWER,
                "label": tr("Answer questions"),
                "description": tr(
                    "Zorec answers free-form and technical questions with the model."
                ),
                "features": [
                    tr("Free-form questions about your systems"),
                    tr("Technical explanations and troubleshooting hints"),
                    tr("Follow-up questions in a conversation"),
                ],
                "risk": "low",
            },
            {
                "id": Capability.EXTERNAL,
                "label": tr("Use providers outside my network"),
                "description": tr(
                    "Names, states and findings of your systems are sent to the selected cloud provider. Secrets are never sent."
                ),
                "features": [tr("Cloud models and linked subscriptions can be used")],
                "risk": "medium",
            },
            {
                "id": Capability.GUIDE,
                "label": tr("Guide me in the app"),
                "description": tr(
                    "Zorec opens pages, highlights elements, fills in forms and draws diagrams."
                ),
                "features": [
                    tr("Opens the right page for a question"),
                    tr("Highlights the element it talks about"),
                    tr("Fills in forms for you to check and send"),
                    tr("Draws diagrams in the side panel"),
                ],
                "risk": "low",
            },
            {
                "id": Capability.PROPOSE,
                "label": tr("Prepare changes"),
                "description": tr(
                    "Zorec prepares changes as jobs. You see the preview and approve them."
                ),
                "features": [
                    tr("Restart, update or move systems after your approval"),
                    tr("Fixes for network insights and findings"),
                ],
                "risk": "low",
            },
            {
                "id": Capability.RUN,
                "label": tr("Act on its own"),
                "description": tr(
                    "Zorec starts jobs without asking where the automation policy allows it. Budgets, windows and the kill switch still apply."
                ),
                "features": [
                    tr("Fixes problems at night without waiting for you"),
                    tr("Answers become actions in categories set to automatic"),
                ],
                "risk": "high",
            },
            {
                "id": Capability.CONSOLE,
                "label": tr("Work in consoles"),
                "description": tr(
                    "In a console you can write @zorec. It proposes commands and runs them after you confirm each one."
                ),
                "features": [
                    tr("@zorec in host and service consoles"),
                    tr("Explains command output and errors"),
                ],
                "risk": "high",
            },
            {
                "id": Capability.ADAPTERS,
                "label": tr("Build adapters"),
                "description": tr(
                    "The model reads a project, writes an adapter and improves it in sealed sandboxes. You approve it before it runs."
                ),
                "features": [tr("New applications from any repository")],
                "risk": "medium",
            },
            {
                "id": Capability.EXECUTE,
                "label": tr("Run commands from the chat"),
                "description": tr(
                    "Zorec runs shell commands on hosts and in containers and reads the output. Under Commands you choose what runs without asking."
                ),
                "features": [
                    tr("Looks up logs, processes and status itself"),
                    tr("Shows every command with its output in the chat"),
                    tr("Fixes problems with commands after your confirmation"),
                ],
                "risk": "high",
            },
            {
                "id": Capability.AGENTS,
                "label": tr("Work for other AI agents"),
                "description": tr(
                    "AI programs with an AI access (such as Hermes Agent or Claude Code) can ask Zorec and hand it tasks, over MCP or A2A. Zorec sees what the access may see; changes become jobs that a person approves."
                ),
                "features": [
                    tr("ask_zorec for MCP programs"),
                    tr("Zorec as an A2A agent"),
                ],
                "risk": "low",
            },
            {
                "id": Capability.TRIAGE,
                "label": tr("Explain in the background"),
                "description": tr(
                    "New incidents and critical findings get a short explanation and a suggested fix."
                ),
                "features": [tr("Explanations on incidents and findings without asking")],
                "risk": "low",
            },
        ],
        "requires": REQUIRES,
    }


class Prefer(StrEnum):
    QUALITY = "quality"
    SPEED = "speed"
    LOCAL = "local"


class Reach(StrEnum):
    """Which models the automatic search may choose, by where they run."""

    LOCAL = "local"  # only models in your network
    SUBSCRIPTION = "subscription"  # and models of your subscriptions
    CLOUD = "cloud"  # and cloud APIs


class Selection(Model):
    """Automatic model search: tests listed models with a fixed suite in the maintenance window."""

    enabled: bool = False
    reach: Reach = Reach.LOCAL
    auto_switch: bool = True
    prefer: Prefer = Prefer.QUALITY
    include: list[str] = Field(default_factory=list)  # glob patterns; empty: all
    exclude: list[str] = Field(
        default_factory=lambda: ["*embed*", "*whisper*", "*tts*", "*image*", "*vision*", "*audio*"]
    )
    providers: list[str] = Field(default_factory=list)  # empty: all configured providers
    max_candidates: int = Field(default=6, ge=1, le=20)
    interval_days: int = Field(default=7, ge=1, le=90)


class ExecMode(StrEnum):
    OFF = "off"  # chat only: Zorec proposes no commands
    CONFIRM = "confirm"  # every command after a click or Enter
    READ_ONLY = "read_only"  # read-only commands run on their own
    AUTO = "auto"  # everything that is not blocked runs on its own


class Execution(Model):
    console: ExecMode = ExecMode.CONFIRM
    chat: ExecMode = ExecMode.CONFIRM
    rounds: int = Field(default=3, ge=1, le=8)  # automatic follow-ups after commands ran


class HasMeta(Protocol):
    def meta(self, key: str) -> str | None: ...


def shares_typed(store: HasMeta) -> bool:
    return store.meta(SHARE_TYPED) == "yes"


def share_typed_effect(on: bool) -> str:
    """The preview of the job, and what the switch means."""
    if on:
        return tr(
            "Zorec's language model may read what is typed into the fields of a page. Secrets "
            "and passwords stay out."
        )
    return tr(
        "Zorec's language model no longer reads what is typed into the fields of a page, only "
        "that something is there and how long it is."
    )


async def switch(rt: Any, action: str, p: dict[str, Any]) -> dict[str, Any]:
    """Run that job (called by the action backends)."""
    await rt.write({"op": "meta", "key": SHARE_TYPED, "value": "yes" if p["on"] is True else ""})
    rt.publish({"type": "zorec.settings"})
    return {"on": shares_typed(rt.store)}


class AISettings(Model):
    enabled: bool = False
    providers: list[ProviderConfig] = Field(default_factory=list)
    active: str | None = None
    fallback: str | None = None
    capabilities: dict[str, bool] = Field(default_factory=lambda: dict(DEFAULT_CAPABILITIES))
    selection: Selection = Field(default_factory=Selection)
    execution: Execution = Field(default_factory=Execution)

    @model_validator(mode="after")
    def _new_permissions(self) -> AISettings:
        # A permission added after settings were stored starts at its default; any other
        # missing permission stays off, as before.
        for cap in ADDED_LATER:
            self.capabilities.setdefault(cap, DEFAULT_CAPABILITIES[cap])
        return self

    def allowed(self, cap: Capability) -> bool:
        if not self.capabilities.get(cap, False):
            return False
        return all(self.allowed(Capability(r)) for r in REQUIRES.get(cap, []))

    def provider(self, provider_id: str | None) -> ProviderConfig | None:
        return next((p for p in self.providers if p.id == provider_id), None)

    def usable(self, provider_id: str | None) -> ProviderConfig | None:
        """The provider if AI is on and it may receive fleet data."""
        cfg = self.provider(provider_id)
        if not self.enabled or cfg is None or not self.allowed(Capability.ANSWER):
            return None
        if leaves_network(cfg) and not self.allowed(Capability.EXTERNAL):
            return None
        return cfg

    def reach(self) -> Reach:
        """The models the search may choose: never beyond your network without the
        permission to send fleet data out."""
        if not self.allowed(Capability.EXTERNAL):
            return Reach.LOCAL
        return Reach(self.selection.reach)  # stored settings give the text


def leaves_network(cfg: ProviderConfig) -> bool:
    """Whether questions to this source's model leave your network. A source in your
    network that says where each model runs (the AI gateway) counts by its model; a
    model it has not described counts as leaving."""
    if not cfg.local:
        return True
    if cfg.model_classes:
        return cfg.model_classes.get(cfg.model or "", "cloud") != "local"
    return False


def status(settings: AISettings) -> dict[str, Any]:
    """Why Zorec uses a model or not, in plain words."""
    active = settings.provider(settings.active)
    if not settings.enabled:
        return {"mode": "rules", "reason": tr("AI is off. Zorec answers with rules.")}
    if active is None:
        return {"mode": "rules", "reason": tr("No model is selected.")}
    if settings.usable(active.id) is None:
        return {
            "mode": "rules",
            "reason": tr(
                "{label} is outside your network, and sending data out is not allowed.",
                label=active.label,
            ),
        }
    return {
        "mode": "model",
        "model": active.model,
        "reason": tr("{label} with {model}", label=active.label, model=active.model or "–"),
    }
