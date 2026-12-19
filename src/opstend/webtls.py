"""The certificate of the web app (and of `/mcp`).

It is self-signed. A browser warns once; a program, such as an AI client on `/mcp`,
refuses unless it is told to trust this certificate **and** the certificate names the
address the program used. So it names the host's names and addresses.
"""

from __future__ import annotations

import contextlib
import datetime
import ipaddress
import os
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DAYS = 825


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


def main(argv: list[str]) -> int:
    """For the installer: `python -m opstend.webtls FOLDER [ADDRESS]`."""
    folder = Path(argv[0])
    write(folder, own_addresses(argv[1] if len(argv) > 1 else ""))
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
