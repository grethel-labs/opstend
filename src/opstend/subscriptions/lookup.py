"""Where OpsTend finds a subscription credential (docs/design-subscriptions.md).

For a service and a holder (`"household"` or `"person:<name>"`) the places are asked in
this order, and the first that has every field needed wins:

1. Vaultwarden, the person's collection (skipped for the household)
2. Vaultwarden, the collection *Household*
3. OpenBao, `subscriptions/people/<person>/<service>` (skipped for the household)
4. OpenBao, `subscriptions/household/<service>`

Without a connected Vaultwarden the lookup starts at 3. OpenBao sealed or out of reach
is not "nowhere": `SourceUnavailable` is raised (`.source` "openbao"), so the caller
says the value waits. The same holds for a connected Vaultwarden that cannot be read
(`.source` "vault"): there is no quiet fall-back to OpenBao, so no older value replaces
what an application runs with. A password manager in which OpsTend's account sees no
household collection counts as one that cannot be read: what is not visible is not gone.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

from opstend import openbao
from opstend.i18n import tr
from opstend.subscriptions import services, store
from opstend.subscriptions.vault.errors import VaultUnavailable

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FoundIn = Literal["vault-person", "vault-household", "openbao-person", "openbao-household"]


class SourceUnavailable(Exception):
    """A place of the lookup could not be read; the message says why, for a person.
    `needs_you`: it stays so until a person puts the password manager's side in order
    (the page Subscriptions says how)."""

    def __init__(
        self, source: Literal["openbao", "vault"], message: str, needs_you: bool = False
    ) -> None:
        super().__init__(message)
        self.source = source
        self.needs_you = needs_you


NEEDS_YOU = ("setup", "wrong_role", "sign_in_failed")  # states of the password manager


@dataclass(frozen=True)
class Found:
    fields: dict[str, str] = field(repr=False)  # the fields needed, with their values
    found_in: FoundIn


class VaultSource(Protocol):
    """Reads one service for one holder from OpsTend's organisation in Vaultwarden:
    `holder` is `"household"` or `"person:<name>"`, as in `resolve`; the source maps it
    to its collection. Answers the service's fields found (empty ones may be left out),
    None when the collection has no single
    entry for it (or several). Raises `VaultUnavailable` when Vaultwarden cannot be
    read: the lookup then stops with SourceUnavailable("vault")."""

    async def find(
        self, rt: Runtime, holder: str, service: services.Service
    ) -> dict[str, str] | None: ...


def vault_source(rt: Runtime) -> VaultSource | None:
    """The password manager, when one is connected; None otherwise."""
    from opstend.subscriptions import vault

    return vault.vault_source(rt)


def _complete(fields: dict[str, str] | None, need: tuple[str, ...]) -> dict[str, str] | None:
    if not fields or not all(fields.get(n) for n in need):
        return None
    return {n: fields[n] for n in need}


async def resolve(
    rt: Runtime, service: str, holder: str, need: Iterable[str] | None = None
) -> Found | None:
    """The credential of `service` for `holder`, from the first place that has every
    field in `need` (default: every field of the service) filled; None when no place
    has it. Raises ValueError for an unknown service, holder or field, and
    SourceUnavailable when OpenBao or a connected Vaultwarden cannot be read."""
    known = store.service_of(rt, service)
    person = store.person_of(holder)
    wanted = tuple(known.fields if need is None else dict.fromkeys(need))
    if not wanted or not set(wanted) <= set(known.fields):
        raise ValueError(tr("{service} has no field {field}.", service=known.name,
                            field=", ".join(sorted(set(wanted) - set(known.fields)))))  # fmt: skip
    vault = vault_source(rt)
    if vault is not None:
        stages = [(store.HOUSEHOLD, "vault-household")]
        if person is not None:
            stages.insert(0, (holder, "vault-person"))
        for asked, where in stages:
            try:
                got = _complete(await vault.find(rt, asked, known), wanted)
            except (VaultUnavailable, SourceUnavailable) as exc:
                # Only the kind: the original's text may hold an entry of the vault.
                mend = isinstance(exc, VaultUnavailable) and str(exc) in NEEDS_YOU
                said = (
                    tr("OpsTend reads nothing from the password manager until its set-up is "
                       "put in order; the page Subscriptions says what is missing.")
                    if mend
                    else tr("Vaultwarden could not be read ({error}).", error=type(exc).__name__)
                )  # fmt: skip
                raise SourceUnavailable("vault", said, mend) from None
            if got is not None:
                return Found(got, where)  # type: ignore[arg-type]
    try:
        if person is not None:
            got = _complete(await store.read(rt, holder, service), wanted)
            if got is not None:
                return Found(got, "openbao-person")
        got = _complete(await store.read(rt, store.HOUSEHOLD, service), wanted)
    except openbao.Unavailable as exc:
        raise SourceUnavailable("openbao", str(exc)) from exc
    return Found(got, "openbao-household") if got is not None else None
