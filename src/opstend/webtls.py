"""The certificate of the web app (and of `/mcp`).

It is self-signed. A browser warns once; a program, such as an AI client on `/mcp`,
refuses unless it is told to trust this certificate **and** the certificate names the
address the program used. So it names the host's names and addresses.

A cluster can have an authority of its own for these certificates instead, trusted once
(see `cluster.webauthority`). It may vouch only for what its name constraints permit.
"""

from __future__ import annotations

import contextlib
import datetime
import ipaddress
import json
import os
import socket
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DAYS = 825
AUTHORITY_DAYS = 1825
LEAF_DAYS = 90  # browsers keep no list of withdrawn certificates of such an authority

#: How much an authority may vouch for: what the fleet uses, every private network,
#: or only the machines there are now.
SCOPES = ("fleet", "private", "exact")
#: Endings that are never public names (RFC 6762, RFC 8375, ICANN's reservation).
PRIVATE_ENDINGS = ("home.arpa", "internal", "local")
_LOOPBACK = ["localhost", "127.0.0.0/8", "::1/128"]
_PRIVATE_NETWORKS = [
    ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
]
_NARROWEST = {4: 16, 6: 64}  # a larger network than this is not taken from a node's word


def own_addresses(configured: str = "") -> list[str]:
    """The names and addresses this machine is likely reached by."""
    name = socket.gethostname()
    found = [name, socket.getfqdn(), "localhost", "127.0.0.1", "::1", configured]
    for family, probe in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        # Which address would be used to reach elsewhere; nothing is sent.
        with contextlib.suppress(OSError), socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect((probe, 9))
            found.append(s.getsockname()[0])
    with contextlib.suppress(OSError):
        found += [str(a[4][0]) for a in socket.getaddrinfo(name, None)]
    return list(dict.fromkeys(a.split("%")[0] for a in found if a))


def _entry(address: str) -> x509.GeneralName | None:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        ascii_only = address.isascii() and 0 < len(address) <= 253
        return x509.DNSName(address) if ascii_only else None
    return None if ip.is_unspecified or ip.is_link_local else x509.IPAddress(ip)


def make(addresses: list[str]) -> tuple[bytes, bytes]:
    """A new certificate for these names and addresses, and its key (both PEM)."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, socket.gethostname()[:64])])
    now = datetime.datetime.now(datetime.UTC)
    names = list(dict.fromkeys(e for e in map(_entry, addresses) if e is not None))
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=DAYS))
        .add_extension(x509.SubjectAlternativeName(names), False)
        # A leaf that signs only itself: trusting it trusts nothing else.
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM), key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


# Below the data folder: what a node serves once it took a certificate of the authority.
ADOPTED = "web/adopted.json"
# A person took this node back to its own certificate: it takes none by itself any more.
OWN = "web/own"


def go_back(data: Path) -> None:
    """Serve this node's own file again (after a restart), until the job runs again."""
    folder = data / "web"
    new = not folder.exists()
    folder.mkdir(mode=0o700, exist_ok=True)
    (data / OWN).touch(mode=0o644)
    (data / ADOPTED).unlink(missing_ok=True)
    if os.geteuid() == 0:
        # `sudo` runs this: the service still has to write and remove what is here.
        owner = data.stat()
        for path in [folder, data / OWN] if new else [data / OWN]:
            os.chown(path, owner.st_uid, owner.st_gid, follow_symlinks=False)


def served(data: Path, own: Path) -> Path | None:
    """The certificate of the authority this node serves in place of its file `own`
    (the one the service was started with), or None: then `own` is served. A file that
    was renewed or exchanged since counts again, whatever it is.
    """
    try:
        taken = json.loads((data / ADOPTED).read_text())
        cert = data / "web" / "tls.crt"
        if taken["replaces"] == fingerprint(own.read_bytes()) and cert.is_file():
            return cert
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


DATA = Path("/var/lib/opstend")  # where an installed OpsTend keeps its data


def presented(own: Path, data: Path = DATA) -> list[Path]:
    """Every certificate the web app of this machine may present: its own file, and the
    one of the authority. Which of them it is changes while it restarts or renews.
    """
    found = []
    for file in (own, data / "web" / "tls.crt"):
        # Not every user of this machine may read the data folder.
        with contextlib.suppress(OSError):
            file.read_bytes()
            found.append(file)
    return found


def write(folder: Path, addresses: list[str]) -> None:
    """Put certificate and key into `folder`, keeping owner and rights of old files."""
    cert, key = make(addresses)
    for file, content, mode in (("tls.key", key, 0o640), ("tls.crt", cert, 0o644)):
        target, part = folder / file, folder / f".{file}.part"
        old = target.stat() if target.exists() else None
        part.unlink(missing_ok=True)
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(fd, "wb") as fh:
            # Owner and rights on the open file, never by path (see service_folder).
            if old is not None:
                os.fchmod(fh.fileno(), old.st_mode & 0o777)
                if os.geteuid() == 0:
                    os.fchown(fh.fileno(), old.st_uid, old.st_gid)
            fh.write(content)
        part.replace(target)


def fingerprint(pem: bytes) -> str:
    digest = x509.load_pem_x509_certificate(pem).fingerprint(hashes.SHA256())
    return ":".join(f"{b:02X}" for b in digest)


def names(pem: bytes) -> list[str]:
    cert = x509.load_pem_x509_certificate(pem)
    try:
        found = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    return [str(entry.value) for entry in found]


def covers(pem: bytes, address: str) -> bool:
    """Whether a program using `address` will accept this certificate's names."""
    wanted = address.strip("[]").casefold()
    try:
        ip = ipaddress.ip_address(wanted)
    except ValueError:
        return wanted in (n.casefold() for n in names(pem))
    return str(ip) in names(pem)


# --- an authority for all nodes ---------------------------------------------------


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text.strip("[]"))
    except ValueError:
        return None


def _private(net: ipaddress.IPv4Network | ipaddress.IPv6Network) -> bool:
    return any(
        net.version == n.version and net.subnet_of(n)  # type: ignore[arg-type]
        for n in _PRIVATE_NETWORKS
    )


def _ending(name: str) -> str:
    return next((e for e in PRIVATE_ENDINGS if name.endswith(f".{e}")), "")


def safe_name(name: str) -> bool:
    """Whether permitting this name cannot permit a public site. An entry permits all
    names below it too, and a short name of letters only could be a top-level domain;
    those never carry digits or hyphens (except encoded ones, `xn--`).
    """
    name = name.lower().rstrip(".")
    if not name or not name.isascii() or not all(c.isalnum() or c in "-." for c in name):
        return False
    if "." in name:
        return True
    return not name.startswith("xn--") and any(c.isdigit() or c == "-" for c in name)


def _network(address: str, reported: str) -> str:
    """The network to permit for a node's address: the one the node says it is in, if
    that is private and not too large; otherwise the address alone.
    """
    ip = ipaddress.ip_address(address)
    try:
        net = ipaddress.ip_interface(reported).network
    except ValueError:
        net = None
    if (
        net is not None
        and net.version == ip.version
        and ip in net
        and net.prefixlen >= _NARROWEST[ip.version]
        and _private(net)
    ):
        return str(net)
    return str(ipaddress.ip_network(address))


def permitted(nodes: dict[str, dict[str, Any]], scope: str = "fleet") -> list[str]:
    """What an authority for these nodes may vouch for: names, and networks written
    `address/length`. `nodes`: id -> {"names": [...], "network": "address/length"}.
    """
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")
    found = list(_LOOPBACK)
    if scope == "private":
        found += [*PRIVATE_ENDINGS, *map(str, _PRIVATE_NETWORKS)]
    for _, node in sorted(nodes.items()):
        for name in node.get("names") or []:
            ip = _address(str(name))
            if ip is not None:
                if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                    continue
                reported = str(node.get("network") or "") if scope != "exact" else ""
                found.append(_network(str(ip), reported))
                continue
            name = str(name).lower().rstrip(".")
            if safe_name(name) and name != "localhost":
                found.append(name if scope == "exact" else _ending(name) or name)
    return list(dict.fromkeys(found))


def allowed(address: str, entries: list[str]) -> bool:
    """Whether a certificate may carry this name or address."""
    ip = _address(address)
    if ip is not None:
        return any("/" in e and ip in ipaddress.ip_network(e) for e in entries)
    name = address.lower().rstrip(".")
    return any("/" not in e and (name == e or name.endswith(f".{e}")) for e in entries)


def _new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _pems(cert: x509.Certificate, key: ec.EllipticCurvePrivateKey) -> tuple[bytes, bytes]:
    return cert.public_bytes(serialization.Encoding.PEM), key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def authority(cluster: str, entries: list[str], days: int = AUTHORITY_DAYS) -> tuple[bytes, bytes]:
    """A new authority that signs server certificates for `entries` and nothing else."""
    key = _new_key()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"OpsTend web {cluster}"[:64])])
    now = datetime.datetime.now(datetime.UTC)
    subtrees: list[x509.GeneralName] = [
        x509.IPAddress(ipaddress.ip_network(e)) if "/" in e else x509.DNSName(e) for e in entries
    ]
    usage = x509.KeyUsage(
        digital_signature=False,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
        .add_extension(usage, True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(x509.NameConstraints(subtrees, None), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .sign(key, hashes.SHA256())
    )
    return _pems(cert, key)


def constraints(ca_pem: bytes) -> list[str]:
    """What an authority may vouch for, read from its certificate."""
    cert = x509.load_pem_x509_certificate(ca_pem)
    found = cert.extensions.get_extension_for_class(x509.NameConstraints).value
    return [str(entry.value) for entry in found.permitted_subtrees or []]


def sign(
    ca_pem: bytes,
    ca_key_pem: bytes,
    public: ec.EllipticCurvePublicKey,
    addresses: list[str],
    days: int = LEAF_DAYS,
    checked: bool = True,
) -> bytes:
    """A server certificate of the authority for `public` and those of `addresses` it
    may vouch for. `checked=False` is for tests of the limits themselves.
    """
    ca = x509.load_pem_x509_certificate(ca_pem)
    signer = serialization.load_pem_private_key(ca_key_pem, password=None)
    if not isinstance(signer, ec.EllipticCurvePrivateKey):
        raise ValueError("the authority's key must be an EC key")
    wanted = [a for a in addresses if not checked or allowed(a, constraints(ca_pem))]
    names = list(dict.fromkeys(e for e in map(_entry, wanted) if e is not None))
    if not names:
        raise ValueError("the authority may vouch for none of these addresses")
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        # Not a host name: without a DNS name, OpenSSL holds the constraints against it.
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OpsTend web app")]))
        .issuer_name(ca.subject)
        .public_key(public)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(min(now + datetime.timedelta(days=days), ca.not_valid_after_utc))
        .add_extension(x509.SubjectAlternativeName(names), False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False
        )
        .sign(signer, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM)


def issue(
    ca_pem: bytes,
    ca_key_pem: bytes,
    addresses: list[str],
    days: int = LEAF_DAYS,
    checked: bool = True,
) -> tuple[bytes, bytes]:
    """`sign` with a new key: (certificate, key)."""
    key = _new_key()
    cert = sign(ca_pem, ca_key_pem, key.public_key(), addresses, days, checked)
    return cert, key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def issued_by(pem: bytes, ca_pem: bytes) -> bool:
    try:
        x509.load_pem_x509_certificate(pem).verify_directly_issued_by(
            x509.load_pem_x509_certificate(ca_pem)
        )
    except Exception:
        return False
    return True


def made_here(pem: bytes) -> bool:
    """Whether this is a certificate `make` wrote, so one that may be replaced. One of
    a person's own, or of an authority, is not.
    """
    try:
        cert = x509.load_pem_x509_certificate(pem)
        kinds = {type(e.value) for e in cert.extensions}
        lifetime = cert.not_valid_after_utc - cert.not_valid_before_utc
        basic = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    except (ValueError, x509.ExtensionNotFound):
        return False
    return (
        cert.issuer == cert.subject
        and kinds == {x509.SubjectAlternativeName, x509.BasicConstraints, x509.ExtendedKeyUsage}
        and basic.critical
        and not basic.value.ca
        and lifetime == datetime.timedelta(days=DAYS, minutes=5)
        and isinstance(cert.public_key(), ec.EllipticCurvePublicKey)
    )


def main(argv: list[str]) -> int:
    """For the installer: `python -m opstend.webtls FOLDER [ADDRESS]`."""
    folder = Path(argv[0])
    write(folder, own_addresses(argv[1] if len(argv) > 1 else ""))
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
