# Publishing an application

An application that runs under OpsTend is sealed in: it has its own network, and its
ports are open only as far as its adapter says. **Publishing** makes one port of an
application reachable under a host name over HTTPS, through the **public entry**. The
entry is the one place that is open to the outside; everything behind it stays where it
is. **Settings → Public access.**

Not only applications OpsTend runs can be published: also a port of a **virtual machine
or container** of a hypervisor, of a **host**, or of a **private address** a node
reaches - see [Publishing anything in the fleet](#publishing-anything-in-the-fleet). And
besides web pages over HTTPS, the entry's host can **forward a TCP or UDP port** as it is
(a game server, a VPN of its own) - see [TCP and UDP ports](#tcp-and-udp-ports).

An entry is **open to everyone** who knows the name, **limited to address ranges**, or
asks people to **sign in first** at the service *Users and sign-in* - see
[Sign-in in front of a name](#sign-in-in-front-of-a-name). Without that service, the
application asks for sign-in itself. If an application has no sign-in of its own and no
sign-in service runs, limit its entry to the ranges you trust (your local network, your
VPN).

## Three ways to fill the slot

| | What happens |
| --- | --- |
| **Nothing** (default) | Nothing is published. An application with a port for the public is reachable in the local network only, and its page says so. |
| **Caddy, run by OpsTend** | OpsTend runs [Caddy](https://caddyserver.com) on a host you choose, gets the certificates and sends each name to its application. A second entry on another host serves the same names. |
| **Your own reverse proxy** | OpsTend only lists, for each public entry, the host name and the address and port to send its requests to. Certificates and routes are yours. OpsTend counts these applications as reached from the internet when it ranks vulnerabilities. |

Setting the entry up and removing it are one job each, with a preview, like every change.

What OpsTend provides is only the default: Caddy can run from **an image of your own**,
and any other proxy can be the entry as **your own reverse proxy**. Both are described
below; the exact contract of each is in
[Interfaces and standards](reference/interfaces.md#public-entry).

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
   seconds for the certificate and for the application's answer through the entry. If
   the name does not answer, it is taken back: the route is removed again and the job
   fails with what the certificate authority said. If the certificate is there but the
   entry gets no answer from the application (HTTP 502 or 504), the name is taken back
   as well, and the job says that the way from the entry to the application is closed.
   A name limited to address ranges answers this probe with 403 (the probe is not in
   the ranges), which says nothing about the application: OpsTend then asks the target
   itself, from a container in the entry's own networks - the way Caddy takes, through
   the same firewall rules; an application on the entry's host is asked over the network
   the two share. Nothing is opened for the probe, and the range check has no exception
   for anyone.

A publication never runs while the public entry is being backed up or updated, and the
other way round: the job that comes second waits and says which job it waits for. All
publications use the same entry, so they run one after the other.

A target the entry cannot reach (an entry at another site, and the VPN does not lead to
the target) is refused before a job exists, with the reason; **Check the name** says it
too once a target is chosen. A job that meets such a target later fails with the same
reason.

The configuration is generated from what is stored: the same public entries always give
the same file. OpsTend keeps a fingerprint of what each host was given; if that differs
from what is stored (an application moved, a host was away), it brings the entry up to
date by itself.

### Whether the target can still be reached

While a name is published, OpsTend looks at it every five minutes. Besides asking the
entry for the name, it opens a connection to the target itself, from a container in the
entry's own networks, so through the same rules as a visitor's request. A sign-in in front
of the name answers before the target is asked; this second question is what notices a
target that is switched off or a firewall that drops the traffic on the way. The page about
public access then says "target cannot be reached" and why: the connection timed out, was
refused, or there is no way to the address. One lost connection is tried once more before
anything is said. A forwarded TCP or UDP port is not asked this way: whether its target
can be reached is not known to OpsTend.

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
  reaches applications at home through [OpsTend's VPN](operations.md#the-site-vpn); OpsTend opens
  exactly the one address and port each publication needs. OpsTend knows such a host
  only by its address inside the VPN: enter its public address under **Public address
  of this entry**, otherwise the checks cannot tell whether a name points to it.

Port 80 only redirects to HTTPS and answers the certificate authority's check. Before
the first name is published, the entry answers on port 443 only.

### A name in the Directory's zone

For a name inside the zone of a connected [Directory](managed-directory.md) (`media.fleet.example`
with a Directory at `dir1.fleet.example`), OpsTend sets the record itself: the publication
job enters it, the preview says so, and withdrawing or removing takes it back. It points to
the entry node's address in the local network, or to the entry's public address when the
node has none. OpsTend asks the Directory about such a name, not a resolver.

- A record OpsTend did not make is never changed, and neither is the record of a node or of
  the Directory itself. The preview says where it leads. It blocks a publication only where
  such an address would block without a Directory too: with a public certificate, when the
  certificate authority would not find the entry there. Otherwise the publication goes live
  and the job says why the name was left.
- A name an application or host of the fleet has goes to the publication while it is
  published. The preview says what stops working under that name, and it returns afterwards.
- A certificate from a public authority needs the name in public DNS too, which OpsTend
  does not touch.
- If the Directory does not answer, publishing with the entry's own certificate and
  withdrawing still work, and the next names round enters or removes the record.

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
up; the entry's host must get the same answer. The authority may also run on the
entry's own host, if it listens on that host's address itself; a container there whose
port is only forwarded is not reached.

Certificates, their keys and the account at the authority are in the entry's volumes
and part of its [backup](backups.md).

## What each public entry sets

- **Who may open it**: everyone, or only the address ranges you name. Other addresses
  get the answer 403 before anything reaches the application. **Change it** on the
  entry's line, under **Access**: a job whose preview shows who may open the name
  before and after. It asks the same as publishing (IPv4 ranges for a TCP or UDP port,
  an explicit choice to open such a port or an administration port to everyone) and
  leaves the sign-in in front as it is. Zorec prepares the same job with
  `prepare_publication_access`.
  An entry in a **virtual machine of its own** is reached through its server, which tells
  it who asks. Where the server cannot do that (an earlier version made the way to the
  entry, or made its configuration), a name limited to address ranges opens for nobody,
  and OpsTend says so; every other name goes on answering.
  Once the server can, bringing the public entry up to date sets it up: OpsTend does that
  by itself while names are closed for want of it, or choose **Check and load the
  configuration again** under Public access. Connections through the entry break off for a
  few seconds.
- **Sign-in first**, if chosen: the sign-in service is asked about each request before
  the application sees it (see below).
- **Paths**, if chosen: parts of the application this name blocks, or opens only after
  sign-in (see [Closed paths](#closed-paths)).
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

## Sign-in in front of a name

With the system service **Users and sign-in** running (an application whose adapter
checks sign-in for the entry, such as authentik), a web entry can ask people to sign in
before anything reaches the application:

- **The default** for a new web entry that is open to everyone. An entry limited to
  address ranges, a TCP or UDP port and the sign-in service's own name have no sign-in
  in front unless you choose it (TCP and UDP cannot have one).
- **Groups**: with groups named, only their members pass; others are refused by the
  sign-in service. Empty: everyone who can sign in. The form lists the groups when the
  sign-in service can name them, otherwise you type them.
- **Change it** on the entry's line, under **Sign-in**: a job like publishing.

How it works: for each request, the entry asks the sign-in service whether the person
is signed in, with the request's method and address but without its body. If the
answer is yes, the request goes on to the application with the headers the sign-in
service names (such as the user name and the groups); a client cannot send those headers
itself, the entry removes them first. Otherwise the person is sent to the sign-in page
and comes back afterwards. WebSockets pass the same way.

Before a name with sign-in opens, the sign-in service is told about it (its *guard* for
the name); a guard it refuses stops the job before anything is published. Withdrawing
or removing the entry removes the guard; one that stays behind is removed by the
reconciler, which asks the sign-in service every ten minutes which names it protects.

**When the sign-in service does not answer**, the names with sign-in answer
**503 - Sign-in is not available right now** and never let anyone through. Stopping or
removing the sign-in service therefore closes them. Publishing a new name with sign-in
needs the service to be installed; without it, the form and the API say what to
install.

Administration ports with sign-in in front need no extra choice.

## Closed paths

Some applications have an administration page beside what people use, under the same
address: Vaultwarden's `/admin`, for example. A web entry has a rule for each path you
name, and it holds for everything below it:

| Rule | What happens under the public name |
| --- | --- |
| **Blocked** | The entry answers 403; nothing reaches the application. |
| **Only after sign-in** | People sign in at the sign-in service first, as [in front of a whole name](#sign-in-in-front-of-a-name), optionally only members of the groups you name. The rest of the name asks nobody. |
| **Open** | As if there were no rule: chosen knowingly. |

- **What the adapter names is blocked** unless you choose otherwise when you publish. An
  adapter names such paths of a port with `closed_paths`
  ([adapter reference](reference/adapter.md)).
- **In the local network nothing changes.** The rule belongs to the public name; at its own
  address the application answers everywhere as before.
- **Change it** on the entry's line, under **Paths**: a job whose preview shows the rules
  before and after. Zorec prepares the same job with `prepare_publication_paths`.
- **A name published before** its adapter named a path stays as it is. The entry's line
  says that the path is open and that nobody has decided yet.
- The entry compares the decoded path, as it was sent and cleaned of `//`, `.` and `..`,
  whatever its case: `/ADMIN`, `//admin`, `/%61dmin` and `/x/../admin` are `/admin`. Where
  two rules meet, the stricter one counts.
- Some applications drop path parameters (`;x`) or take `\` for `/`. The entry reads a path
  that way too: `/;x/admin` is `/admin`, and `/api;v=1/users` stays open. Where a path sent
  with `..` leads then depends on the application, so it is closed as soon as it names the
  rule's segments in their order, such as `/x/..;/admin`. Browsers resolve `..` before they
  ask, so people do not notice. The application gets every path as it was sent.
- Not compared: a path the application decodes a second time (`/%2561dmin`), and characters
  that only look like others or that an application turns into others (Unicode).
- A name that asks for sign-in as a whole can block paths, but a path cannot ask on its own:
  the sign-in service keeps one set of groups per name.
- When the sign-in service does not answer, a path with sign-in answers 503; without such a
  service it stays closed.
- Rules are stored only once every node has the node feature `entry-paths`: an older node
  would serve the name without them. Until then, publishing such a port says which nodes to
  update.
- **Going back to an OpsTend version without closed paths opens them again**, without a
  word: that version does not know the rules and loses them. Withdraw such names first.
- A reverse proxy of your own gets the blocked paths in its list (`blocked_paths`) and must
  refuse them itself.

## What the entry can reach

The entry's container is sealed in like every application: no access to its host or
your local network. For each publication OpsTend opens exactly one way:

- **Application on the same host**: a network of their own between the entry and that
  one service, which leads nowhere else.
  An application in a Proxmox container has an address of its own: there the server
  passes its ports on through a forwarder, and the entry shares that network with the
  forwarder.
- **Application on another host**: the firewall of the entry's host lets the entry's
  network reach that one address and port. If the port is one the adapter marks as for
  the public (`exposure: public`), the application's host accepts new connections to it
  only from the entry while the publication is live - the local network no longer
  reaches it directly. That is the same for a UDP port as for a TCP port. A port for the local network (`exposure: lan`) stays reachable
  there.
- **Containers and virtual machines of a server that may use such a port**: what they
  send there leaves under their server's address. Their server therefore drops it, unless
  an approved way leads there (the entry itself, a service the application uses). A
  program of the server itself is not affected. Refused attempts are in that server's
  kernel log, marked `opstend-refused` (`journalctl -k | grep opstend-refused`). The
  address there is already the server's; `IN=` and `PHYSIN=` name the network or the
  guest's card the attempt came from. An application that talked to such a port directly
  has to use its published name instead.
- **Application with internet access in a Proxmox container**: the server passes none of
  its ports on by itself. A publication makes the forwarder for exactly its port, and
  withdrawing it takes the forwarder away again; the application stays reachable at its own
  address as before. For an entry on the same server nothing is opened on the server. For
  an entry elsewhere the server listens on that port, and the forwarder and the firewall
  let only the entry in, also where the port is meant for the local network. Where another
  application already listens on the port, publishing says which.
- **Entry on an external host**: through OpsTend's VPN. An external host may otherwise
  reach only OpsTend itself; the hub lets it reach the one address and port.

A server that does not answer stops a publication only where that publication needs a rule on
it: the application's server, the servers of the entries and the way through the VPN. Rules of
other servers are noted as open, tried again until confirmed, and the job names them.

A web name cannot be published for a stopped application: nothing would answer there, so
OpsTend says so right away. Start it first. Stopping it later keeps the publication.

The entry holds ports 80 and 443 on every address of its host. An application whose own
port is 80 or 443 can still run there: on that host OpsTend publishes it on a free port
from 20000 on instead, keeps that port with the application, and the entry and the
application's page use it. Inside, the application keeps its own port.

A **sandbox** runs beside the application it is a copy of. Where its port is taken on
that host, or is its application's (also while that one is removed and may come back),
the sandbox is published on a free port from 20000 on, and its page shows the address.
Taken into operation, the application has its own port again.

## Publishing anything in the fleet

**Settings → Public access → Public entries → Publish** opens one form for every kind of
target; the page of a virtual machine, a container or a host has **Publish a port**,
which opens the same form with the target chosen.

| Target | Where the entry sends requests |
| --- | --- |
| **An application** | Where it publishes its port, as above. |
| **A virtual machine or container** of a hypervisor | The address its facts name: one in a network the VPN knows first, then a private one. Container bridges inside it (`172.17.0.0/16`, `10.88.0.0/16`), IPv6 and link-local addresses are left out. |
| **A host** | Its address. |
| **An address in your network** | A private IPv4 address (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`) that a node reaches; by default the VPN hub. The entry's own addresses are refused. |

The way to the target is the one described above: one address and port the entry's
network may reach and, for an entry at another site, a passage through the VPN hub to
the target's own address. That address must be in a network the VPN leads to; otherwise
the public entry says so. OpsTend does not manage the target's firewall, so nothing is
guarded there.

A target that **only the VPN hub reaches** - a container on an internal bridge the hub
is the gateway of, for example - needs no change to the VPN when the entry's host may
reach only OpsTend (the default for a host at another site): the entry's host sends
exactly that one address into the tunnel, and the hub lets it through to the one port of
the publication only. The hub's network is never opened as a whole, and an external host
with access to the whole local network is not widened this way. The hub says which
networks it reaches itself (the networks of its interfaces and its other routes, not its
default route); an address it has no route for stays refused. Withdrawing the
publication takes the address back out of the tunnel. The hub's **own** address (its web
interface on 8006, for example) works the same way.

A target that **speaks HTTPS itself** (Proxmox on port 8006, for example) is reached
over HTTPS when you tick that box, and the entry checks its certificate
([the target's certificate](#the-targets-certificate)).

**Targets change.** A virtual machine that gets another address, or moves to another
node, makes the entry out of date; OpsTend proposes the job that brings it up to date,
with the new address and passage. OpsTend knows a running virtual machine's address from
its guest agent (the *QEMU Guest Agent* option on, and the agent running in the VM), or,
without an answer, from the fixed address cloud-init gave it. A virtual machine that is
stopped, or whose address is not known that way, leads nowhere: its old address may
belong to another machine by now. A target that was removed marks its public entry as broken, with what to do.

**Administration ports** - SSH (22), remote desktop (3389), VNC (5900), Proxmox (8006),
OpsTend (8443), Cockpit (9090) - open to everyone and without a sign-in in front need an
explicit choice in the form; ask for sign-in or limit them to address ranges instead
where you can.

### The target's certificate

When you publish a target that speaks HTTPS, OpsTend reads its certificate and the
preview says what the entry will check. It takes the first of these that works:

| Check | When | A renewed certificate |
| --- | --- | --- |
| **Public authorities** | the certificate is from an authority browsers trust; its name counts | passes |
| **An authority of yours** | you gave its certificate, or the target sends it along | passes, for the same name |
| **Exactly this certificate** | nobody else vouches for it (self-signed) | waits for you to confirm it |

**Compare the fingerprint** in the preview with the one the target shows itself before you
approve: only you can tell that it is the right machine.

- **Another certificate later:** the entry refuses it at once, and the name answers 502.
  OpsTend shows it as a finding and prepares the job that confirms the new certificate. That
  job always waits for a person. The exception is OpsTend's own web certificate: the node
  knows a new one from its own file, so your automation settings decide. OpsTend looks every
  five minutes; until then the name answers 502.
- **Published before this check existed:** the name goes on as it was, unchecked, and
  OpsTend prepares the job that turns the check on.
- **Not checked** stays possible: choose it when publishing, or under **Target** on the
  entry. The entry then says so. Certificates that name no host and no address, and targets
  outside the private IPv4 networks, cannot be checked in any other way.
- If you go back to an earlier version of OpsTend, that version does not check the target.

## TCP and UDP ports

Choose **TCP port** or **UDP port** under *How*: the entry's host forwards a **public
port** to the target's port as it is. There is no certificate and nobody signs in in
front of it, so such a port needs **address ranges** or the explicit choice to open it
to everyone. Only the entry OpsTend runs can do this.

- The entry's host gets the forward in a table of its own, `inet opstend_entry_l4`,
  through the root command `opstend entry-forward-apply` (the forwards as JSON on stdin).
  The table is replaced in one step and read back; what the host holds is what the page
  shows. It is loaded again at boot.
- For TCP, OpsTend also connects from the entry's host to the target, without sending
  anything: in the publish job and at every look afterwards. When nothing takes the
  connection the job says so and the page shows *target cannot be reached*; the name stays
  published. UDP has no connection to ask for, so only the forward itself is checked.
- The target sees the entry's host as the sender, so its answers go back the same way.
- An application's UDP port is open on its server only while the application has internet
  access; publishing it without says so.
  A UDP port of an application in Proxmox containers or in a virtual machine on libvirt
  cannot be published yet; publishing says so.
- Where the entry's host has its address on a bridge with a network card and filters
  bridged traffic (`bridge-nf-call-iptables`, as with an active Proxmox firewall), a port
  forwarded to a target in that same network does not answer from that network; through the
  VPN it does. The job and the publication's page say so.
- Ports 22, 80, 443, 8443 and the VPN's port are never forwarded, and a public port is
  forwarded for one public entry only; TCP and UDP of the same number are two ports.
- For an entry at another site, the VPN hub gets a passage of the same protocol to the
  target. UDP passages need every node at a version that has them.
- The entry's node needs a version with the node feature `entry-l4`.
- An application on the entry's own host cannot be forwarded this way.
- Your provider's or your router's firewall must let the public port through to the
  entry's host.

## The list of services to open

`GET /api/web-apps` names every hosted service with a web interface of its own, for a
start page or for bookmarks. Anyone with the role viewer may read it. A service is
listed when its adapter says where its pages are (`web`, see the
[adapter format](reference/adapter.md)) or a published web name leads to it; nothing is
guessed from a port number.

| Field | Meaning |
|---|---|
| `id` | Stays the same while the service exists |
| `name` | What people call it |
| `kind` | `application`, or `system-service` for one that fills a slot |
| `state` | As in the list of applications; a stopped service is listed too |
| `url` | The published address, or null; a withdrawn name is not given |
| `local_url` | The address in the local network, or null |
| `sign_in` | The fleet's sign-in stands before `url` |
| `site`, `host_name` | Where it runs, or null |
| `host_down` | Nobody hears from its host, so `state` may be old |

A program that only shows the list needs no more than that: create its API token with
`POST /api/tokens` and `{"name": "bookmarks", "role": "viewer", "only": "web-apps"}`.
The token reads this list and nothing else.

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

**Removing the entry itself** takes its firewall rules and its ways through the VPN
from the hosts first, then the container and its data, certificates included. The
public entries stay in the list, shown as not served: nothing answers for them, and
OpsTend no longer counts their applications as reached from the internet. An entry you
set up later serves them again, with new certificates.

## What is logged and counted

Caddy writes one line per request (JSON: time, address, name, path, status, duration)
to `access.log` in the entry's `logs` volume. The file rotates at 20 MB; five files and
at most 30 days are kept. The log is not part of the backup.

The application's page shows, for each public entry: whether DNS points to the entry,
until when the certificate is valid and who issued it, the last error (also when the
entry no longer reaches the application), and **how many requests** it had since it was
published. OpsTend counts them from the access log every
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

## An image of your own

By default the entry runs the official Caddy image, and OpsTend offers its updates like
those of any application. You can run Caddy from another image instead - one built with
plugins, or a copy in your own registry: **Which Caddy runs?** when you set the entry
up, or **Change the image** on a running entry.

- Name the image **by its digest** (`registry.example.org/caddy@sha256:…`). A tag alone
  is refused: it can point to another image tomorrow, and what was checked would no
  longer be what runs.
- When the job is prepared, OpsTend fetches the image on the entry's host and runs two
  commands in it, sealed in like the entry itself and without a network: `caddy version`
  (it must be Caddy 2) and `caddy validate` with the configuration this entry would get.
  If either fails, nothing is prepared and the answer says why - for example that the
  image contains Caddy 1, or which part of the configuration its Caddy does not know.
- The image runs with the same seal as OpsTend's: read-only file system, the same
  capabilities, the admin interface on the same Unix socket. The job loads the
  configuration through that socket as its last step; if that fails, a new entry is
  removed again and a switched one runs its previous image again.
- Switching a running entry is tried on a copy of its data first; the names it serves
  do not answer for a moment while it restarts.
- The entry shows the image and the version Caddy in it reports.
- **Updates of an image of your own are yours.** OpsTend offers none for it; to update,
  build or copy the new image and change the entry to its digest. *Use the image
  OpsTend provides* goes back to the default.

An adapter of your own cannot be the public entry: everything but the image is part of
how OpsTend keeps the entry sealed in, loads its configuration and backs it up.

## Your own reverse proxy

If you run nginx, Traefik, HAProxy or a Caddy that OpsTend should not manage, choose
**I run a reverse proxy myself**. Public entries are then still added, withdrawn and
removed in OpsTend, but OpsTend changes nothing on any host. Your proxy reads the list
of host names and where each one leads:

```sh
curl -H "Authorization: Bearer $TOKEN" https://opstend.example:8443/api/public-entry/routes
```

Each route has `hostname`, `upstream` (address and port), `scheme` (`http`, or `https`
where the target answers over HTTPS itself), `application` (empty for a virtual machine,
host or address), `access` (address ranges that may open it; empty means anyone),
`blocked_paths` (paths your proxy must refuse, with everything below them) and
`max_upload_mb`. TCP and UDP ports are not in the list: only the entry OpsTend runs
forwards them. The list is complete:
**a name that is not in it must not be served**. That is how a withdrawal reaches your
proxy, so read the list regularly. Certificates, the proxy's configuration and its
updates stay yours. The fields are defined in
[Interfaces and standards](reference/interfaces.md#your-own-reverse-proxy).

## With a file

```yaml
public_entry:
  hosts: [edge-01]            # or: external: true
  acme_email: ops@example.org
  public_addresses: [203.0.113.7]
  # image: registry.example.org/caddy@sha256:…   # an image of your own; leave out for OpsTend's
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
- Sign-in at the entry needs the system service Users and sign-in; one sign-in service
  serves all names. No wildcard names.
- A file (`opstend apply`) publishes applications only; virtual machines, hosts,
  addresses and TCP or UDP ports are published in the web app or through the API.
- At most two entries; both use the same certificate authority, and each gets its own
  certificates.
- The DNS-01 check is not used, so every name must be reachable by the certificate
  authority on port 80 or 443.
