"""A target that speaks HTTPS with a certificate the test makes."""

import contextlib
import datetime
import ipaddress
import socket
import ssl
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from opstend import webtls

PEM = serialization.Encoding.PEM
HERE = "127.0.0.1"


class Made:
    """A certificate and its key."""

    def __init__(self, common: str, sans=(), signer: "Made | None" = None, ca=False, days=30):
        self.key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])
        now = datetime.datetime.now(datetime.UTC)
        made = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(signer.cert.subject if signer else name)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=60))
            .not_valid_after(now + datetime.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        )
        if sans:
            made = made.add_extension(x509.SubjectAlternativeName(list(sans)), critical=False)
        self.cert = made.sign((signer or self).key, hashes.SHA256())
        self.pem = self.cert.public_bytes(PEM).decode()
        self.fingerprint = webtls.fingerprint(self.pem.encode())


ADDRESS = x509.IPAddress(ipaddress.ip_address(HERE))


@contextlib.contextmanager
def serving(folder, leaf: Made, *chain: Made, port: int = 0):
    """An HTTPS server with this certificate; yields its port and what it was sent."""
    pem, key = folder / f"{leaf.fingerprint[:8]}.pem", folder / f"{leaf.fingerprint[:8]}.key"
    pem.write_text("".join(c.pem for c in (leaf, *chain)))
    key.write_bytes(
        leaf.key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(pem, key)
    listening = socket.create_server((HERE, port))
    received: list[bytes] = []

    def serve():
        while True:
            try:
                raw, _ = listening.accept()
            except OSError:
                return
            with contextlib.suppress(OSError), context.wrap_socket(raw, server_side=True) as tls:
                tls.settimeout(2)
                received.append(tls.recv(4096))
                if received[-1]:
                    tls.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
                    )

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listening.getsockname()[1], received
    finally:
        with contextlib.suppress(OSError):
            listening.shutdown(socket.SHUT_RDWR)  # ends the waiting accept, frees the port
        listening.close()
        thread.join(5)
