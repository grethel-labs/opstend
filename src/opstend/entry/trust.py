"""How the entry knows the target behind a name that speaks HTTPS itself.

A publication with `upstream_https` keeps what the target's certificate is checked
against (`TargetTrust`):

* `public`: the authorities browsers trust, for the name in the certificate. It may be
  renewed at any time.
* `authority`: one authority, which the target sent or a person gave. Certificates it
  issues later for the same name are accepted.
* `certificate`: exactly this certificate, where nothing else vouches for it. A new one is
  confirmed first.
* `none`: not checked, chosen by a person.

Nothing stored means the publication is from before this existed: the connection is
encrypted, the certificate is not checked, and OpsTend asks a person to confirm it.

What is stored was seen when the entry was published and confirmed with its fingerprint.
OpsTend reads the certificate through `opstend entry-certificate` (`look`), which runs
as root on a host near the target through the agent: it takes a private IPv4 address, a
port and what to check against, does TLS handshakes and nothing else, and prints
certificates. Caddy checks every connection by itself (`opstend.entry.caddy`), so a
target that shows another certificate is refused at once, whatever OpsTend has seen.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import socket
import ssl
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from pydantic import BaseModel, ConfigDict, Field, field_validator

from opstend import webtls
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.core.store import Store

# In a node's feature list: its entry checks the target. A node without it would serve the
# name without the check (`workloads.holdback`).
FEATURE = "entry-target-certificate"
COMMAND = "entry-certificate"
# What `look` may be told to connect to: the private networks a publication may lead to.
# Never the machine itself or its link, where services without a sign-in and cloud
# metadata live.
NETWORKS = tuple(
    ipaddress.IPv4Network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)
NAME = re.compile(
    r"(?=.{1,253}\Z)[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)
MAX_PEM = 16 * 1024
MAX_CHAIN = 8
MAX_NAMES = 4
TIMEOUT = 5.0  # for each step of a handshake
LIMIT = 45  # seconds for the whole command


def reachable(address: str) -> bool:
    """Whether `look` may connect to this address."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return any(ip in n for n in NETWORKS)


def one_certificate(pem: str) -> x509.Certificate:
    """The certificate in a text; ValueError unless it is exactly one."""
    found = x509.load_pem_x509_certificates(pem.encode())
    if len(found) != 1:
        raise ValueError("exactly one certificate is needed")
    return found[0]


class TargetTrust(BaseModel):
    """What a target's certificate is checked against."""

    model_config = ConfigDict(extra="ignore")

    check: Literal["public", "authority", "certificate", "none"]
    name: str = ""  # the name (or IPv4 address) the certificate must carry
    pem: str = Field(default="", max_length=MAX_PEM)  # authority, certificate: that one
    fingerprint: str = ""  # of `pem`, SHA-256
    subject: str = ""  # whom `pem` names; public: who issued the certificate
    until: datetime | None = None
    # OpsTend's own web certificate, known from its file on the node and not from what a
    # connection showed.
    own: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if value and not NAME.fullmatch(value):
            raise ValueError("not a host name or address")
        return value

    @property
    def checked(self) -> bool:
        return self.check != "none"

    def mark(self) -> str:
        """The same for the same check, for keys and comparisons."""
        said = "\n".join((self.check, self.name.lower(), self.fingerprint or self.pem))
        return hashlib.sha256(said.encode()).hexdigest()[:16]

    def der(self) -> str:
        """`pem` as Caddy takes it."""
        raw = one_certificate(self.pem).public_bytes(serialization.Encoding.DER)
        return base64.b64encode(raw).decode()


class Look(BaseModel):
    """What `opstend entry-certificate` is asked."""

    model_config = ConfigDict(extra="forbid")

    address: str
    port: int = Field(ge=1, le=65535)
    trust: TargetTrust | None = None  # does the target still pass this?
    authority: str = Field(default="", max_length=MAX_PEM)  # an authority a person gave

    @field_validator("address")
    @classmethod
    def _address(cls, value: str) -> str:
        if not reachable(value):
            raise ValueError("only a private IPv4 address is looked at")
        return value

    @field_validator("authority")
    @classmethod
    def _authority(cls, value: str) -> str:
        if value:
            one_certificate(value)
        return value


class Seen(BaseModel):
    """What was found. `why` is one of `REASONS`, `detail` what the TLS library said."""

    model_config = ConfigDict(extra="ignore")

    ok: bool | None = None  # whether the target passes the check asked about; None: unknown
    found: TargetTrust | None = None  # how it can be checked now, unless `ok`
    why: str = ""
    detail: str = Field(default="", max_length=300)


# --- on the host -----------------------------------------------------------------------


def _context(pem: str = "", public: bool = False) -> ssl.SSLContext:
    """Checks like Caddy: against one certificate, or the authorities of the browsers."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if public:
        import certifi

        context.load_verify_locations(certifi.where())
    elif pem:
        context.load_verify_locations(cadata=pem)
        # The given certificate is enough, whether or not it is an authority's root.
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    else:
        # Only read here, to be shown to a person; nothing is sent over this connection.
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def _shake(look: Look, context: ssl.SSLContext, name: str) -> list[x509.Certificate]:
    """One handshake: the certificates the target sent, its own first."""
    with (
        socket.create_connection((look.address, look.port), timeout=TIMEOUT) as raw,
        context.wrap_socket(raw, server_hostname=name or None) as tls,
    ):
        if hasattr(tls, "get_unverified_chain"):
            chain = list(tls.get_unverified_chain())
        else:  # Python 3.12
            sent = tls._sslobj.get_unverified_chain()  # type: ignore[attr-defined]
            chain = [ssl.PEM_cert_to_DER_cert(c.public_bytes()) for c in sent]
    return [x509.load_der_x509_certificate(c) for c in chain[:MAX_CHAIN]]


def _passes(look: Look, name: str, pem: str = "", public: bool = False) -> str:
    """Empty when the target passes this check, else what is wrong."""
    try:
        _shake(look, _context(pem, public), name)
    except ssl.SSLCertVerificationError as exc:
        return str(exc.verify_message or exc.reason or "refused")[:300]
    except ssl.SSLError as exc:
        return str(exc.reason or "refused")[:300]
    return ""


def _names(cert: x509.Certificate, address: str) -> list[str]:
    """What the certificate can be asked for: the target's address where it is named, then
    its names, then other addresses."""
    try:
        said = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (x509.ExtensionNotFound, ValueError):
        return []
    dns = [n.replace("*", "opstend", 1) for n in said.get_values_for_type(x509.DNSName)]
    ips = [str(i) for i in said.get_values_for_type(x509.IPAddress)]
    ordered = [i for i in ips if i == address] + dns + [i for i in ips if i != address]
    return [n for n in dict.fromkeys(ordered) if NAME.fullmatch(n)][:MAX_NAMES]


def _is_ip(name: str) -> bool:
    return bool(re.fullmatch(r"[0-9.]+", name))


def _is_authority(cert: x509.Certificate) -> bool:
    try:
        return cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except (x509.ExtensionNotFound, ValueError):
        return False


def _said(name: x509.Name) -> str:
    return "".join(c for c in name.rfc4514_string() if c.isprintable())[:200]


def of_certificate(
    check: Literal["authority", "certificate"], cert: x509.Certificate, name: str
) -> TargetTrust:
    return TargetTrust(
        check=check,
        name=name,
        pem=cert.public_bytes(serialization.Encoding.PEM).decode(),
        fingerprint=":".join(f"{b:02X}" for b in cert.fingerprint(hashes.SHA256())),
        subject=_said(cert.subject),
        until=cert.not_valid_after_utc,
    )


def ours(store: Store, found: TargetTrust, address: str) -> TargetTrust | None:
    """The check for a certificate of OpsTend's web authority: that authority, so that a
    renewal or another node of the cluster needs no new confirmation.
    """
    doc = store.get("web_authority", "current")
    if doc is None or not found.pem:
        return None
    ca = doc["ca"]
    if not webtls.issued_by(found.pem.encode(), ca.encode()):
        return None
    if not webtls.covers(found.pem.encode(), address):
        return None
    check = of_certificate("authority", one_certificate(ca), address)
    check.own = True
    return check


def _choose(look: Look) -> Seen:
    """The best way to check this target: public authorities, an authority, this very
    certificate. Each is tried in a handshake before it is offered."""
    plain = _context()
    first = _shake(look, plain, "")
    names = _names(first[0], look.address)
    if not names:
        return Seen(why="no_name")
    detail = ""
    if look.authority:
        authority = one_certificate(look.authority)
        for name in names:
            if not (detail := _passes(look, name, look.authority)):
                return Seen(found=of_certificate("authority", authority, name))
        return Seen(why="authority", detail=detail)
    for name in names:
        if not _is_ip(name) and not _passes(look, name, public=True):
            issuer = _said(first[0].issuer)
            return Seen(found=TargetTrust(check="public", name=name, subject=issuer))
    for name in names:
        # A server with several names may show another certificate for this one.
        sent = first if _is_ip(name) else _shake(look, plain, name)
        offers = [("authority", c) for c in sent[:0:-1] if _is_authority(c)][:1]
        for check, cert in [*offers, ("certificate", sent[0])]:
            trust = of_certificate(check, cert, name)  # type: ignore[arg-type]
            if not (detail := _passes(look, name, trust.pem)):
                return Seen(found=trust)
    return Seen(why="refused", detail=detail)


def look(asked: Look) -> Seen:
    """Whether the target passes `asked.trust`, and if not (or without one), how it can be
    checked."""
    try:
        if asked.trust is not None and asked.trust.checked:
            t = asked.trust
            wrong = _passes(asked, t.name, t.pem, public=t.check == "public")
            if not wrong:
                return Seen(ok=True)
            seen = _choose(asked)
            return seen.model_copy(update={"ok": False, "detail": seen.detail or wrong})
        return _choose(asked)
    except ssl.SSLError as exc:
        return Seen(why="no_tls", detail=str(exc.reason or "")[:300])
    except OSError as exc:
        return Seen(why="unreachable", detail=str(exc.strerror or exc)[:300])
    except ValueError:  # a certificate that cannot be read
        return Seen(why="refused")


# --- in words --------------------------------------------------------------------------


def reason(why: str, detail: str = "") -> str:
    """Why a target cannot be checked, for people."""
    texts = {
        "no_name": tr(
            "The target's certificate names no host and no address, so nothing can be compared."
        ),
        "authority": tr("The target's certificate is not from the authority you gave."),
        "no_tls": tr("The target does not answer over HTTPS on this port."),
        "unreachable": tr("OpsTend could not read the certificate: the target does not answer."),
        "not_private": tr(
            "OpsTend reads certificates only at private IPv4 addresses, and this target has "
            "another one."
        ),
        "old": tr(
            "OpsTend could not read the certificate: the hosts near the target cannot do that "
            "yet. Update OpsTend there first."
        ),
    }
    said = texts.get(why) or tr("The target's certificate cannot be checked.")
    if detail and why in ("authority", "refused"):
        return tr("{said} ({detail})", said=said, detail=detail)
    return said


def described(trust: TargetTrust | None) -> str:
    """How the target is checked, for a preview."""
    if trust is None:
        return tr("not checked, nobody has decided yet")
    if trust.check == "none":
        return tr("not checked")
    if trust.check == "public":
        return tr("checked with the public authorities, for the name {name}", name=trust.name)
    if trust.check == "authority":
        return tr(
            "issued by the authority {subject} for {name}; fingerprint of the authority "
            "(SHA-256) {fingerprint}",
            subject=trust.subject or "?",
            name=trust.name,
            fingerprint=trust.fingerprint,
        )
    said = tr(
        "exactly the certificate with the fingerprint (SHA-256) {fingerprint}, valid until {date}",
        fingerprint=trust.fingerprint,
        date=trust.until.date().isoformat() if trust.until else "?",
    )
    if trust.own:
        return tr("{said}; OpsTend's own, known from its file on this node", said=said)
    return said


def short(trust: TargetTrust | None) -> str:
    """One short word for a title: the start of the fingerprint."""
    if trust is None or not trust.checked:
        return tr("not checked")
    return trust.fingerprint[:23] or trust.name


def old_nodes(store: Store) -> list[str]:
    """Nodes whose entry would not check the target."""
    from opstend.workloads import holdback

    resting = holdback.asleep(store)
    return sorted(
        str(n.get("name") or n["id"])
        for n in store.list("node")
        if n.get("state") != "left"
        and FEATURE not in (n.get("features") or [])
        and n.get("name") not in resting
    )


def wait_text(names: list[str]) -> str:
    return tr(
        "Update OpsTend on these nodes first: {names}. An older version would not check "
        "the target's certificate.",
        names=", ".join(names),
    )


# --- what waits for a person -------------------------------------------------------------


def wanted(store: Store, adapters: dict[str, Any]) -> list[dict[str, Any]]:
    """A finding and a job for each live name whose target shows another certificate than
    the confirmed one, or whose target nobody confirmed yet, in the form of
    `selfmanage.system_services`. From what `service.observe` saw last."""
    from opstend.core.jobs import Step
    from opstend.entry import service

    if service.provider(store, adapters) != "managed" or old_nodes(store):
        return []
    declined = {j.get("idempotency_key") for j in store.where("job", "state", "rejected")}
    out: list[dict[str, Any]] = []
    for pub in service.publications(store):
        trust, status = pub.upstream_trust, pub.status
        if pub.state != "live" or not pub.upstream_https or pub.protocol != "http":
            continue
        if trust is not None and (not trust.checked or status.target_ok is not False):
            continue
        found = status.target_found
        if found is None and status.target_why in ("", "unreachable", "old"):
            continue  # nothing is known about its certificate now
        key = f"entry:target-certificate:{pub.id}:{found.mark() if found else 'none'}"
        what = {"hostname": pub.hostname, "target": service.target_name(store, pub)}
        if trust is None:
            why = tr(
                "The entry encrypts the way to {target} behind {hostname} and does not check "
                "who answers there",
                **what,
            )
        elif trust.own and found is not None and found.own:
            why = tr(
                "OpsTend has a new web certificate, known from its file on this node, and the "
                "entry still checks {hostname} against the old one",
                hostname=pub.hostname,
            )
        else:
            why = tr(
                "{target} behind {hostname} shows another certificate than the confirmed one, "
                "so the entry no longer sends requests there. Either it was renewed, or "
                "something else answers in its place: compare the fingerprint at the target",
                **what,
            )
        item: dict[str, Any] = {
            "target": service.job_target(pub),
            "key": key,
            "title": tr(
                "Confirm the certificate behind {hostname}: {before} → {after}",
                hostname=pub.hostname,
                before=short(trust),
                after=short(found) if found else "?",
            ),
            "reason": why,
            # OpsTend knows its own new certificate from its file: the policy decides.
            "ask": not (trust is not None and trust.own and found is not None and found.own),
            "steps": [],
        }
        if found is None:
            item["rule"] = tr(
                "{reason} Choose under Settings, Public access, how it is checked",
                reason=reason(status.target_why),
            )
        elif key in declined:
            item["rule"] = tr(
                "You declined this certificate. Choose under Settings, Public access, how the "
                "target is checked"
            )
        else:
            if item["ask"]:
                item["rule"] = tr(
                    "Only a person can tell whether this is the right one, so it waits for your "
                    "approval, whatever the automation settings say"
                )
            item["steps"] = [
                Step(
                    action="publication.target_certificate",
                    params={"publication": pub.id, "trust": found.model_dump(mode="json")},
                )
            ]
        out.append(item)
    return out
