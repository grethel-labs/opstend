"""Finding an object by its id or by its name: people and models use names."""

from typing import Protocol

from fastapi import HTTPException

from opstend.i18n import tr


class Named(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str: ...


def by_id_or_name[T: Named](items: list[T], wanted: str, missing: str) -> T:
    """One item by its id, or by a name that only it has (in any case); a host also by
    its machine name (`hostname`). Several items of that name: 409 with their ids."""
    found = next((x for x in items if x.id == wanted), None)
    if found is not None:
        return found
    want = wanted.strip().lower()
    named = [x for x in items if x.name.lower() == want]
    if not named:
        named = [x for x in items if str(getattr(x, "hostname", "") or "").lower() == want]
    if len(named) == 1:
        return named[0]
    if named:
        raise HTTPException(
            409,
            tr(
                "Several systems are called {name}. Use one of these ids: {ids}",
                name=wanted,
                ids=", ".join(sorted(x.id for x in named)[:6]),
            ),
        )
    raise HTTPException(404, missing)
