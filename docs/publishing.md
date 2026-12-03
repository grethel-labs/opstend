# Publishing an application

An application that runs under OpsTend is sealed in: it has its own network, and its
ports are open only as far as its adapter says. **Publishing** makes one port of an
application reachable under a host name over HTTPS, through the **public entry**. The
entry is the one place that is open to the outside; everything behind it stays where it
is. **Settings → Public access.**

An entry is either **open to everyone** who knows the name or **limited to address
ranges**. It does not ask people to sign in - the application does that itself. If an
application has no sign-in of its own, limit its entry to the ranges you trust (your
local network, your VPN).

## Three ways to fill the slot

| | What happens |
| --- | --- |
| **Nothing** (default) | Nothing is published. An application with a port for the public is reachable in the local network only, and its page says so. |
| **Caddy, run by OpsTend** | OpsTend runs [Caddy](https://caddyserver.com) on a host you choose, gets the certificates and sends each name to its application. A second entry on another host serves the same names. |
| **Your own reverse proxy** | OpsTend only lists, for each public entry, the host name and the address and port to send its requests to. Certificates and routes are yours. OpsTend counts these applications as reached from the internet when it ranks vulnerabilities. |

Setting the entry up and removing it are one job each, with a preview, like every change.

## What happens when you publish

On the application's page, **Public entries → Add a public entry**: the port, the host
name, who may open it, and where the certificate comes from. **Check the name** runs the
checks without changing anything. **Prepare** shows the job; after you approve it:

1. The firewall of the hosts is set (see *What the entry can reach* below).
2. Caddy checks the new configuration (`caddy validate`). A configuration it refuses is
   never loaded; the one in use stays, and the job fails with Caddy's own reason.
3. Caddy loads it. Requests in progress finish; the ports never stop answering. Open
   WebSocket connections end at a load and are opened again by the browser.
4. OpsTend asks the entry for the name, from the entry's own host, and waits up to 90
   seconds for the certificate. If the name does not answer, it is taken back: the
   route is removed again and the job fails with what the certificate authority said.

The configuration is generated from what is stored: the same public entries always give
the same file. OpsTend keeps a fingerprint of what each host was given; if that differs
from what is stored (an application moved, a host was away), it brings the entry up to
date by itself.

### The checks before publishing

| Check | Blocks the job |
| --- | --- |
| The name is a full host name in lowercase, without `*` | yes |
| No other public entry uses the name | yes |
| An entry exists and runs | yes |
| The name's DNS record (type A) points to the entry | yes, for certificates from the entry's authority |
| The name has no record of type AAAA (the entry answers over IPv4) | yes, for certificates from the entry's authority |
| Ports 80 and 443 answer at that address | no: a warning, because many routers do not answer their own public address from inside |

Each failed check says what to do, for example which DNS record to create.

## DNS and your router

- Create a DNS record of **type A** for each name that points to the address the
  internet reaches the entry at. At home that is your router's public address; enter it
  under **Public address of this entry** so that OpsTend can check names against it.
- At home, **forward TCP ports 80 and 443** on your router to the entry's host.
- A host with a public address somewhere else (a rented server) needs no forwarding. It
  reaches applications at home through [OpsTend's VPN](network-modules.md); OpsTend opens
  exactly the one address and port each publication needs.

Port 80 only redirects to HTTPS and answers the certificate authority's check. Before
the first name is published, the entry answers on port 443 only.

## Certificates

**From the entry's certificate authority** (the default): Caddy gets a certificate for
each name with ACME ([RFC 8555](https://www.rfc-editor.org/rfc/rfc8555)), using the
HTTP-01 or the TLS-ALPN-01 check, and renews it by itself. The authority is Let's
Encrypt unless you give another ACME directory when you set the entry up - any authority
that speaks ACME, such as your own step-ca - with its root certificate if public lists
do not know it, and optionally a contact e-mail.

**From Caddy's own authority**: for names that are not public (a name only your local
DNS knows). Caddy signs the certificate itself. Browsers warn until your devices trust
its root certificate, which is in the entry's `data` volume under
`caddy/pki/authorities/local/root.crt`. Caddy's own authority was chosen over the
certificate authority of the cluster because that one stands for OpsTend's nodes: a
certificate from it for an application's name would let a container pass for part of
OpsTend. If you run an authority of your own, use it through ACME instead.

An authority in a private network (an address such as `192.168.1.30`, or a name that
leads to one) is otherwise out of reach for a sealed-in container. OpsTend opens the way
to exactly that address and port for the entry. For a name, the leading node looks it
up; the entry's host must get the same answer.

Certificates, their keys and the account at the authority are in the entry's volumes
and part of its [backup](backups.md).

## What each public entry sets

- **Who may open it**: everyone, or only the address ranges you name. Other addresses
  get the answer 403 before anything reaches the application.
- **Security headers**, where the application does not send its own:
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`,
  `X-Frame-Options: SAMEORIGIN`. `Strict-Transport-Security` (180 days, for the one
  name) is turned on only after OpsTend has seen a certificate from the entry's
  authority work for that name - never for Caddy's own authority.
- **Limits**: uploads up to 1 GB (settable per entry through the API), 10 seconds for
  the head of a request, 5 minutes for an idle connection and for an application's
  answer to begin.
- **HTTP/1.1 and HTTP/2**, and WebSockets in both. HTTP/3 is not offered: it would need
  UDP port 443 open as well.
- A name that is not published gets **no connection** (there is no certificate for it);
  a request whose name does not match its connection gets the answer 421.

## What the entry can reach

The entry's container is sealed in like every application: no access to its host or
your local network. For each publication OpsTend opens exactly one way:

- **Application on the same host**: a network of their own between the entry and that
  one service, which leads nowhere else.
- **Application on another host**: the firewall of the entry's host lets the entry's
  network reach that one address and port. If the port is one the adapter marks as for
  the public (`exposure: public`), the application's host accepts new connections to it
  only from the entry while the publication is live - the local network no longer
  reaches it directly. A port for the local network (`exposure: lan`) stays reachable
  there.
- **Entry on an external host**: through OpsTend's VPN. An external host may otherwise
  reach only OpsTend itself; the hub lets it reach the one address and port.

An application whose port 80 or 443 is published on a host cannot run on the same host
as the entry, which holds these ports there; OpsTend says so when you place it.

## Withdrawing and removing

**Withdraw** stops serving a name and keeps the entry in the list: the route is removed,
Caddy loads the configuration, and OpsTend checks from the entry's host that the name no
longer answers. Open connections to the name end. **Publish again** brings it back with
the certificate it had. **Remove** deletes the entry for good.

When an application that the internet reaches has a vulnerability that is known to be
exploited, OpsTend proposes to withdraw its public entries; the application keeps
running inside. With full automation and the matching permission it does so by itself
and tells you.

Closing an application off, moving it or removing it is followed by the entry: it no
longer sends requests where nothing should answer.

## What is logged and counted

Caddy writes one line per request (JSON: time, address, name, path, status, duration)
to `access.log` in the entry's `logs` volume. The file rotates at 20 MB; five files and
at most 30 days are kept. The log is not part of the backup.

The application's page shows, for each public entry: whether DNS points to the entry,
until when the certificate is valid and who issued it, the last error, and **how many
requests** it had since it was published. OpsTend counts them from the access log every
five minutes; at a rotation the requests of the last minutes before it can be missed.

Every job (publish, withdraw, remove, setting the entry up) is in the audit log with who
asked for it and who approved it.

## How ports 80 and 443 work

Containers under OpsTend run without any privileges (`--cap-drop=ALL`, no new
privileges, their own user range). Two things let Caddy answer on ports below 1024
anyway: inside its own network space every port counts as unprivileged
(`net.ipv4.ip_unprivileged_port_start=0`, which affects only that container), and the
adapter may name exactly one extra capability, `NET_BIND_SERVICE`, because the official
image marks its program with it and would not start otherwise. The root file system is
read-only. Caddy's admin interface listens on a Unix socket inside the container;
nothing outside can change its configuration, and OpsTend loads one by running
`caddy reload` in the container.

## With a file

```yaml
public_entry:
  hosts: [edge-01]            # or: external: true
  acme_email: ops@example.org
  public_addresses: [203.0.113.7]
publications:
  - hostname: media.example.org
    app: jellyfin
  - hostname: status.example.org
    app: kuma
    access: [192.168.1.0/24]
    certificate: internal
```

See [opstend apply](reference/apply.md). A name that leads elsewhere is never moved by a
file; it is reported as different.

## Limits

- IPv4 only: the entry does not listen on IPv6, and a name with a record of type AAAA is
  refused for certificates from the entry's authority.
- No sign-in at the entry (forward authentication) and no wildcard names.
- At most two entries; both use the same certificate authority, and each gets its own
  certificates.
- The DNS-01 check is not used, so every name must be reachable by the certificate
  authority on port 80 or 443.
