"""Settings about where OpsTend looks and what it connects to: the sources of new services,
what a build may reach, an own service for vulnerability data, the backup targets, an
external Directory, and which nodes may be controllers. See `opstend.settings_index`.

They have an action of their own (`CONNECT`): a node that knows only the settings before
these sees a job with an action it does not know, and leaves it alone.
"""

from __future__ import annotations

import hashlib
import logging
import re
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ClassVar

import httpx
from pydantic import ValidationError

from opstend import directory, secretstore, vulndata
from opstend.adapters import freeipa
from opstend.api.auth import Role
from opstend.builder import published
from opstend.cluster import controllers, placement
from opstend.i18n import joined, said, tr
from opstend.refusals import plain
from opstend.secrets import MissingKey
from opstend.settings_index import GROUPS, Doc, Group, Kind, Refused, Saving, Setting, _in, _options
from opstend.workloads import locations, pending
from opstend.workloads.catalog import SourceBuild

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.settings_change import Change

CONNECT = "settings.change_connection"
log = logging.getLogger("opstend.settings")


def _certificate(pem: Any) -> str:
    """An authority by its SHA-256, which is what a person compares."""
    try:
        data = ssl.PEM_cert_to_DER_cert(str(pem).strip())
    except ValueError:  # several in one file
        data = str(pem).strip().encode()
    return f"SHA-256 {hashlib.sha256(data).hexdigest()}"


class Connection(Group):
    action: ClassVar[str] = CONNECT


# -- where OpsTend looks for new services -------------------------------------------------

TOKENS = "catalog/tokens/"
TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")
OURS = ("secret_id", "has_token")  # of a source: set by OpsTend, not by who changes it


class Sources(Connection):
    key, page, reads = "sources", "/apps/sources", Role.VIEWER

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        ids = [s["id"] for s in doc["sources"] if s["kind"] == published.SourceKind.GITHUB]
        return [
            Setting("catalog/sources", tr("Sources of new services"), Kind.LIST, ("sources",),
                    tr("Where OpsTend looks for services that projects publish for it."),
                    {"items": "object"}),
            *(Setting(f"{TOKENS}{x}", _in(x, tr("GitHub token")), Kind.SECRET,
                      help=tr("It is sent only to api.github.com and goes with its source."))
              for x in ids),
        ]  # fmt: skip

    @staticmethod
    def _open(sources: published.Sources) -> Doc:
        """Without the ids of the stored tokens."""
        return {
            "sources": [s.model_dump(mode="json", exclude={"secret_id"}) for s in sources.sources]
        }

    def read(self, rt: Runtime, subject: str) -> Doc:
        return self._open(published.load(rt.store))

    def default(self, rt: Runtime, subject: str) -> Doc:
        return self._open(published.default_sources())

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        given = [
            {k: v for k, v in x.items() if k not in OURS} if isinstance(x, dict) else x
            for x in doc["sources"]
        ]
        try:
            return self._open(published.Sources.model_validate({"sources": given}))
        except ValidationError as exc:
            details = "; ".join(plain(e["msg"]) for e in exc.errors()[:4])
            raise Refused(tr("Check the sources: {error}", error=details[:300])) from exc

    def fits(self, rt: Runtime, c: Change) -> None:
        if any(v and not TOKEN.fullmatch(v) for v in c.secrets.values()):
            raise Refused(tr("This is not a GitHub token."))

    def held(self, rt: Runtime, setting: str) -> bool:
        wanted = setting.removeprefix(TOKENS)
        return any(s.id == wanted and s.secret_id for s in published.load(rt.store).sources)

    def seal_ready(self, rt: Runtime, setting: str) -> None:
        if rt.vault.outside is not None:
            rt.vault.outside(f"catalog/{setting.removeprefix(TOKENS)}")

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        before = {s.id: s for s in published.load(rt.store).sources}
        sources = published.Sources.model_validate(new)
        for s in sources.sources:
            was, typed = before.get(s.id), how.secrets.get(f"{TOKENS}{s.id}")
            # A token belongs to a source on GitHub; another kind in its place loses it.
            if was and was.kind == s.kind == published.SourceKind.GITHUB and typed != "":
                s.secret_id = was.secret_id
            if typed:
                s.secret_id = f"catalog-source-{s.id}"
                doc = rt.vault.seal(
                    s.secret_id, typed, label=f"GitHub token: {s.id}", owner=f"catalog/{s.id}"
                )
                await rt.write({"op": "put", "kind": "secret", "id": s.secret_id, "data": doc})
        kept = {s.secret_id for s in sources.sources}
        for s in before.values():
            if s.secret_id and s.secret_id not in kept:
                try:
                    rt.vault.discard(s.secret_id)
                except MissingKey:
                    log.warning("the old token of source %s stays in OpenBao for now", s.id)
                await rt.write({"op": "delete", "kind": "secret", "id": s.secret_id})
        await rt.write({"op": "meta", "key": published.META, "value": sources.model_dump_json()})
        typed_for = {k.removeprefix(TOKENS): v for k, v in how.secrets.items()}
        rt.audit.record(
            how.by,
            "catalog.sources",
            "catalog/sources",
            detail={
                "sources": [f"{s.kind}:{s.id}" for s in sources.sources if s.enabled],
                "tokens_set": sorted(k for k, v in typed_for.items() if v),
                "tokens_removed": sorted(k for k, v in typed_for.items() if not v),
            },
        )


# -- what a build from source may reach ---------------------------------------------------

NEXT = "/next"  # behind an adapter's id: its new version that waits for approval


class BuildHosts(Connection):
    key, page, reads = "builds", "/apps/program/{subject}", Role.VIEWER

    def subjects(self, rt: Runtime) -> Iterator[str]:
        for kind, end in (("adapter", ""), (pending.KIND, NEXT)):
            yield from sorted(f"{d['id']}{end}" for d in rt.store.list(kind) if d.get("build"))

    @staticmethod
    def _of(subject: str) -> tuple[str, str]:
        name = subject.removesuffix(NEXT)
        return (pending.KIND if name != subject else "adapter"), name

    def _adapter(self, rt: Runtime, subject: str) -> Doc:
        doc = rt.store.get(*self._of(subject))
        if doc is None or not doc.get("build"):
            raise Refused(tr("This adapter builds nothing from source."), 404)
        return doc

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        adapter = self._adapter(rt, subject)
        name = str(adapter.get("name") or adapter["id"])
        if subject.endswith(NEXT):
            name = f"{name} {adapter.get('version', '')}".strip()
        return [Setting(f"catalog/build-hosts/{subject}", _in(name, tr("The build may reach")),
                        Kind.LIST, ("hosts",),
                        tr("Host names the build of its images reaches through OpsTend's outbound proxy."))]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        return {"hosts": list(self._adapter(rt, subject)["build"].get("egress_hosts") or [])}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"hosts": []}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        build = {**self._adapter(rt, subject)["build"], "egress_hosts": doc["hosts"]}
        try:
            return {"hosts": SourceBuild.model_validate(build).egress_hosts}
        except ValidationError as exc:
            raise Refused(plain(exc.errors()[0]["msg"])[:300]) from exc

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        (kind, name), doc = self._of(subject), self._adapter(rt, subject)
        doc["build"]["egress_hosts"] = new["hosts"]
        await rt.write({"op": "put", "kind": kind, "id": name, "data": doc})
        rt.audit.record(how.by, "adapter.build_hosts", f"adapter/{name}",
                        detail={"hosts": new["hosts"], "pending": kind == pending.KIND})  # fmt: skip

    def target(self, subject: str) -> str:
        return f"adapter/{subject.removesuffix(NEXT)}"


# -- vulnerability data --------------------------------------------------------------------

SERVICE_KEY = "security/service/key"


class OwnService(Connection):
    """A service for vulnerability data that runs elsewhere. No address: none of your own."""

    key, page = "vulnerability", "/apps/system"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        name = tr("Your own service for vulnerability data")
        return [
            Setting("security/service/address", _in(name, tr("Address")), Kind.TEXT, ("address",),
                    tr("OpsTend sends it the names and versions of installed packages. It is tested before it is saved. Empty: no service of your own."),
                    {"max_length": 300}),
            Setting(SERVICE_KEY, _in(name, tr("Key")), Kind.SECRET,
                    help=tr("It belongs to one address: another one needs it again.")),
            Setting("security/service/authority",
                    _in(name, tr("Certificate authority (PEM, if not a public one)")),
                    Kind.TEXT, ("ca_pem",), limits={"max_length": 20000}, private=True,
                    shows=_certificate),
        ]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        now = vulndata.load(rt)
        own = now.provider == "external"
        return {"address": now.address if own else "", "ca_pem": now.ca_pem if own else ""}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"address": "", "ca_pem": ""}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        if vulndata.load(rt).provider == "managed":
            raise Refused(
                tr("OpsTend runs the service itself. Stop it first, then connect your own."), 409
            )
        given = vulndata.Settings(address=doc["address"], ca_pem=doc["ca_pem"])
        if not given.address.strip():
            return self.default(rt, subject)
        try:
            return {"address": vulndata.checked_address(rt, given.address), "ca_pem": given.ca_pem}
        except ValueError as exc:
            raise Refused(said(exc)) from exc

    def fits(self, rt: Runtime, c: Change) -> None:
        if not c.new["address"]:
            # The key goes with the address it was given for.
            c.secrets = {SERVICE_KEY: ""} if self.held(rt, SERVICE_KEY) else {}
        elif SERVICE_KEY in c.secrets and not c.secrets[SERVICE_KEY]:
            raise Refused(tr("Enter the key of the service."))

    def asks(self, rt: Runtime, c: Change) -> str:
        """A key belongs to one address, and only a person types it."""
        if not c.new["address"] or c.secrets.get(SERVICE_KEY):
            return ""
        changed = c.new["address"] != c.old["address"] or not self.held(rt, SERVICE_KEY)
        return "key" if changed else ""

    async def ready(self, rt: Runtime, new: Doc, secrets: dict[str, str]) -> Doc:
        if not new["address"]:
            return {}
        tried = await vulndata.test(rt, new["address"], secrets.get(SERVICE_KEY, ""), new["ca_pem"])
        if not tried["ok"]:
            why = [tried["problem"], *([tried["advice"]] if tried.get("advice") else [])]
            raise Refused(joined(why, " "))
        return tried

    def held(self, rt: Runtime, setting: str) -> bool:
        own = vulndata.load(rt).provider == "external"
        return own and rt.store.get("secret", vulndata.KEY) is not None

    def seal_ready(self, rt: Runtime, setting: str) -> None:
        if not rt.demo and (reason := secretstore.not_ready(rt)):
            raise Refused(reason, 409)

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        async with rt.slot_lock:
            if not new["address"]:
                await vulndata.save(rt, vulndata.without_service(chosen=True))
                await vulndata.forget_key(rt)
                await vulndata.scan_soon(rt)
                rt.audit.record(how.by, "vulnerability_data.none", vulndata.TARGET)
                return
            key = how.secrets.get(SERVICE_KEY)
            if not key and new["address"] != old["address"]:
                # The way back (`fits` lets no request come here): the stored key is the
                # other's.
                await vulndata.forget_key(rt)
            await vulndata.switch(rt, vulndata.Settings(provider="external", **new), key or None)
            rt.audit.record(how.by, "vulnerability_data.external", vulndata.TARGET,
                            detail={"address": new["address"]})  # fmt: skip
            if new["address"] != old["address"]:
                await vulndata.scan_soon(rt)


# -- only a person -------------------------------------------------------------------------


class ByPerson(Connection):
    """What needs something a job cannot hold (a password) or a comparison: its page asks
    for that, and so does the approval of a job prepared any other way (`Group.asks`). A
    person signed in approves it."""

    gate = "proof"

    def permit(self, rt: Runtime, s: Any, old: Doc, new: Doc, *, in_person: bool) -> bool:
        return True


class BackupTargets(ByPerson):
    key, page = "backup-targets", "/settings?tab=storage"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        known = [(str(x["id"]), str(x["name"])) for x in rt.store.list(locations.KIND)]
        return [Setting("storage/backup-targets", tr("Backup targets"), Kind.LIST, ("targets",),
                        tr("Every backup is copied to each of these, in this order. A target that is down does not hold up the others."),
                        {"items": "object", **_options(*known)})]  # fmt: skip

    def asks(self, rt: Runtime, c: Change) -> str:
        return "password"

    def read(self, rt: Runtime, subject: str) -> Doc:
        return {"targets": [{"id": t.location, "keep": t.keep.model_dump(mode="json")}
                            for t in locations.rules(rt.store).backup_targets]}  # fmt: skip

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"targets": []}

    @staticmethod
    def _targets(doc: Doc) -> list[locations.BackupTarget]:
        return [locations.BackupTarget(location=t["id"], keep=t["keep"]) for t in doc["targets"]]

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        seen: set[str] = set()
        for t in self._targets(doc):
            if locations.get(rt.store, t.location) is None:
                raise Refused(tr("This storage location no longer exists."))
            if rt.store.get(locations.SUPERSEDED, t.location):
                raise Refused(tr("This storage is already replaced and for reading only."))
            if t.location in seen:
                raise Refused(tr("A storage location can be a backup target only once."))
            seen.add(t.location)
        return doc

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        from opstend.api.storage import lock

        found = self._targets(new)
        async with lock(rt):
            await locations.write_rules(rt.write, found)
        there = [locations.get(rt.store, t.location) for t in found]
        rt.audit.record(how.by, "storage.rules", "cluster",
                        detail={"where": [locations.describe(x) for x in there if x]})  # fmt: skip


@contextmanager
def _verified() -> Iterator[None]:
    try:
        yield
    except (TimeoutError, httpx.HTTPError, OSError, ValueError, freeipa.Unavailable) as exc:
        raise Refused(tr("The FreeIPA connection could not be verified.")) from exc


class ExternalDirectory(ByPerson):
    key, page = "directory", "/apps/system"

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        name = tr("External FreeIPA")
        return [
            Setting("directory/mode", tr("Directory in use"), Kind.CHOICE, ("mode",),
                    limits=_options(("directory", tr("Run by OpsTend")), ("own", tr("External")),
                                    ("disabled", tr("Not set up")))),
            Setting("directory/external/hostname", _in(name, tr("Host name")), Kind.TEXT,
                    ("hostname",), limits={"max_length": 253}),
            Setting("directory/external/address", _in(name, tr("Address")), Kind.TEXT,
                    ("address",), limits={"max_length": 15}, private=True),
            Setting("directory/external/authority", _in(name, tr("CA certificate")), Kind.TEXT,
                    ("ca_pem",), limits={"max_length": 32768}, private=True, shows=_certificate),
            Setting("directory/external/fingerprint", _in(name, tr("CA fingerprint")), Kind.TEXT,
                    ("ca_sha256",),
                    tr("Verify the CA fingerprint with the FreeIPA administrator. Switching servers does not move users, groups or enrolled hosts.")),
        ]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        saved = (rt.store.get(directory.KIND, directory.SETTINGS) or {}).get("connection") or {}
        fields = directory.ExternalConnection.model_fields
        return {"mode": directory.selected(rt), **{k: saved.get(k, "") for k in fields}}

    def default(self, rt: Runtime, subject: str) -> Doc:
        fields = directory.ExternalConnection.model_fields
        return {"mode": "disabled", **dict.fromkeys(fields, "")}

    @staticmethod
    def _connection(doc: Doc) -> directory.ExternalConnection:
        fields = directory.ExternalConnection.model_fields
        return directory.ExternalConnection(**{k: doc[k] for k in fields})

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        if doc["mode"] == "own":
            self._connection(doc)  # the model says what is wrong
        elif not all(isinstance(doc[k], str) for k in directory.ExternalConnection.model_fields):
            raise Refused(tr("Text is needed."))
        return doc

    def fits(self, rt: Runtime, c: Change) -> None:
        # Switching the Directory off, or back to the one OpsTend runs, is not done here.
        if c.new["mode"] != "own":
            raise Refused(tr("Only the change to an external Directory can be prepared."))

    def asks(self, rt: Runtime, c: Change) -> str:
        return "fingerprint"

    def shown(self, rt: Runtime, c: Change) -> str:
        return str(c.new["ca_sha256"])

    async def ready(self, rt: Runtime, new: Doc, secrets: dict[str, str]) -> Doc:
        with _verified():
            return await directory.observed(rt, self._connection(new))

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        if new["mode"] == "own":
            with _verified():
                await directory.connect_external(rt, self._connection(new))
        else:  # the way back to what was there: OpsTend looks at it again by itself
            doc = dict(rt.store.get(directory.KIND, directory.SETTINGS) or {})
            doc.pop("verified", None)
            doc.pop("connection", None)
            if new["hostname"]:
                doc["connection"] = self._connection(new).model_dump()
            await rt.write({"op": "put", "kind": directory.KIND, "id": directory.SETTINGS,
                            "data": {**doc, "mode": new["mode"]}})  # fmt: skip
        rt.audit.record(how.by, "directory.external", "directory")


# -- who may be a controller ---------------------------------------------------------------


class Controllers(Connection):
    key, page, reads = "controllers", "/cluster", Role.VIEWER

    def subjects(self, rt: Runtime) -> Iterator[str]:
        yield from sorted(str(n["id"]) for n in rt.store.list("node"))

    def settings(self, rt: Runtime, subject: str, doc: Doc) -> list[Setting]:
        name = str((rt.store.get("node", subject) or {}).get("name") or subject)
        return [Setting(f"cluster/controllers/{subject}", _in(name, tr("May be a controller")),
                        Kind.YES_NO, ("may",),
                        tr("Controllers decide for the whole cluster. OpsTend changes who votes by itself, one node at a time."))]  # fmt: skip

    def read(self, rt: Runtime, subject: str) -> Doc:
        node = next((n for n in rt.fleet().nodes() if n.id == subject), None)
        if node is None:
            raise Refused(tr("Unknown node"), 404)
        return {"may": placement.may_vote(node)}

    def default(self, rt: Runtime, subject: str) -> Doc:
        return {"may": True}

    def check(self, rt: Runtime, subject: str, doc: Doc) -> Doc:
        if blockers := rt.controller_choice(subject, bool(doc["may"])):
            raise Refused(blockers[0], 409)
        return {"may": bool(doc["may"])}

    def permit(self, rt: Runtime, s: Any, old: Doc, new: Doc, *, in_person: bool) -> bool:
        return True  # whoever prepared it: a person signed in approves it

    def remarks(self, rt: Runtime, c: Change) -> list[str]:
        return list(controllers.view(rt, c.subject, c.new["may"])["warnings"])

    async def save(self, rt: Runtime, subject: str, old: Doc, new: Doc, how: Saving) -> None:
        await rt.set_controller(subject, new["may"])
        rt.audit.record(how.by, "cluster.controller", f"node/{subject}", detail=new)

    def target(self, subject: str) -> str:
        return f"node/{subject}"


GROUPS.update(
    (g.key, g)
    for g in (Sources(), BuildHosts(), OwnService(), BackupTargets(), ExternalDirectory(),
              Controllers())
)  # fmt: skip
