# Design: publish any service behind one sign-in, and panels from services

Status: approved by the owner (2026-12-12). Owner's request, in short: selected services of the fleet,
whatever node they run on, are reachable under a sub-domain of one external node, behind
one sign-in that takes its people from the Directory; and services bring their own pages
and settings into the OpsTend web app through one standard adapter, so that OpsTend needs
no custom code per service. The Directory is the first service with such pages.

## Why

- The owner runs a home cluster and one rented server outside (the external node). People
  outside the home network must reach chosen web applications (example: a tabletop
  service on a home node) under `<name>.<domain>` of the external node, and nothing else.
- Everything reachable from the internet has to sit behind a sign-in. People and groups
  are kept in one place, the Directory (FreeIPA).
- Every new service so far needed its own page in OpsTend. That does not scale and is the
  opposite of replaceable providers.

## Goals

1. **Publish any target**: a port of an application OpsTend runs (as today), of a
   virtual machine or container of a hypervisor (Proxmox guest), of a host, or of a
   private address a node reaches. Web (HTTP/HTTPS through the entry's reverse proxy) and,
   separately, raw TCP/UDP. Only what a person publishes is reachable.
2. **One sign-in in front**: each web publication can require sign-in through the
   identity slot, limited to groups. Public publications ask for it by default.
3. **identity service** (grethel-labs/identity, authentik): own people and groups when run
   alone; with OpsTend, people and groups come from the Directory; both together are
   possible (emergency account, guests).
4. **Panels**: one declarative standard by which an application OpsTend runs brings pages
   into the OpsTend web app (facts, tables, forms, actions). OpsTend renders them in its own
   look and languages; every change is a job with preview, approval and audit.
5. **Directory panel**: people, groups, lock/unlock, group membership, DNS records and
   enrolled hosts, through the panel standard. identity gets a panel too.
6. Small fixes found in the live test: the external node is listed under its provider's
   host name; an application with port 80/443 cannot run on the entry host; the advisories
   job "Mirror Ubuntu" fails every 10 minutes.

## Non-goals

- A sign-in in front of raw TCP/UDP publications (impossible without a client; the page
  says so and limits them by address ranges instead).
- Running foreign JavaScript or HTML inside the OpsTend web app.
- Replacing the Directory's own administration interface; a panel covers daily work, the
  full FreeIPA interface stays reachable (link, behind sign-in).
- Directory DNS and resolvers (parts 3+4 of docs/design-directory.md, PR #298) and host
  enrolment (part 5): built in that program, not here.

## Anti-goals (failure even if it works)

- A service reachable from the internet that nobody chose to publish, or a published
  admin interface (Proxmox UI, SSH, Directory UI) without sign-in by default.
- The Directory or the sign-in becoming a bootstrap dependency of OpsTend: OpsTend's own
  local emergency sign-in and the entry keep working when identity or the Directory is down
  (publications that require sign-in then answer 503 with a clear page, never open up).
- A panel that lets a service change OpsTend's state or bypass approval.
- A second sign-in system inside OpsTend next to identity (one provider per slot).

## Approaches considered

**Sign-in.** (a) authentik as the identity service, people from the Directory over LDAP,
forward-auth at the entry — chosen: OIDC for applications, second factor, guests, and the
Directory stays the one source. (b) A small sign-in page inside OpsTend that checks
passwords against the Directory — fast to build, but no second factor, no OIDC for
applications, and a twin of the identity slot. (c) authentik inside the Directory VM —
couples the internet-facing sign-in to DNS and host sign-in; rejected.

**Panels.** (a) Declarative pages: the adapter describes pages; data and actions come from
commands in the service's container with JSON output (the existing adapter `actions`
mechanism) — chosen: no network port, no foreign code in OpsTend, OpsTend's look and
languages, approval for free. (b) Embedding the service's own web UI in a frame through
OpsTend — every service looks different, and its code runs next to OpsTend's admin
session; kept only as the "open the service's own interface" link through the entry with
sign-in. (c) Web components / JavaScript bundles from services — most flexible, but
foreign code in OpsTend's origin; rejected.

**Raw TCP/UDP.** (a) nftables DNAT on the entry host into the VPN — chosen: no extra
software, works for UDP. (b) Caddy layer4 plugin — a non-standard Caddy build, no UDP
worth having.

## Design

### Part A: publish any target (OpsTend)

- A publication gets a **target** instead of only `workload_id/service/port`:
  `{kind: workload, workload, service, port}` (today), `{kind: guest, guest, port}`
  (a hypervisor guest by its id, e.g. `pve:<cluster>:<vmid>`; its address comes from the
  guest's facts and follows it when it changes), `{kind: host, host, port}`, or
  `{kind: address, address, port, via}` (a private IPv4 that node `via` reaches; default
  the VPN hub). Existing publications are read as `kind: workload` unchanged.
- The way from the entry: as today when the entry is on the same network; for an entry on
  a VPN peer, a **passage** peer → target address:port through the hub (the existing
  `vpn.passages`), with the hub's address as source where the target's own gateway is not
  the hub. The 502/504 check of PR #292 applies to every kind.
- **Protocol**: `http` (default, through Caddy with certificate, as today) or `tcp`/`udp`
  (layer 4): the entry host forwards a public port with nftables (DNAT into the passage,
  in OpsTend's own table on that host, made and removed by the job, read back). Layer-4
  publications have no certificate and no sign-in; they require address ranges or an
  explicit "open to everyone" choice with a warning.
- **Admin ports** (a short list: 22, 8006, 8443 of OpsTend, 9090, the Directory's web
  port, …) published without sign-in need an explicit choice; the default is sign-in.
- **Where people do it**: the Publishing page gets *Publish* with a target picker
  (applications, virtual machines and containers, hosts, address); guest and host detail
  pages get *Publish a port*. Preflight checks as today (DNS points to the entry, port
  answers from the entry's side).
- Removing a guest/host or changing its address re-plans the passage (reconciler proposes
  the job) or marks the publication broken with what to do.

### Part B: sign-in in front of publications (OpsTend + identity)

- Publication field `sign_in`: `none` | `required` with `groups: [..]` (empty = everyone
  who can sign in). Default `required` for public web publications once the identity slot
  is filled by an application that offers forward-auth; before that the form explains
  that it needs identity and offers to install it.
- **Contract of the identity slot for forward-auth**, declared by the identity adapter
  (not authentik-specific): `forward_auth: {service, port, path, copy_headers}` and two
  actions `guard-add {hostname, groups}` / `guard-remove {hostname}`. OpsTend calls them in
  the publish/remove job (read back with `guard-list`). Caddy gets a `forward_auth`
  (reverse_proxy to the identity service's auth path, copying the named headers) before
  the route's `reverse_proxy`, for that name only. WebSockets keep working.
- The identity service itself is published (e.g. `auth.<domain>`) without sign-in, as a
  normal web publication the install offers.
- When identity does not answer, guarded names answer 503 with a short page; they never
  open up.
- OpsTend's own sign-in can use identity through the existing OIDC settings
  (`identity/oidc.py`), filled automatically from identity's `client-key-add` (an OIDC
  client per application). The local emergency sign-in stays.

### Part C: identity service (grethel-labs/identity)

- OCI-based OpsTend application: authentik server + worker + PostgreSQL as one linked
  application (pinned upstream images by digest), plus a small **glue** container of the
  repo (Python) that speaks to authentik's API and implements the OpsTend-facing actions:
  `client-key-add/-revoke` (OIDC client), `guard-add/-remove/-list`, `source-status`, and
  the panel commands. Bootstrap token and admin password are secrets OpsTend makes.
- **People**: authentik's own users and groups always work (standalone use, emergency
  account, guests). With `uses: [{slot: directory}]` OpsTend gives it the Directory's LDAPS
  address, CA and a read-only bind account of its own; glue makes an LDAP source that syncs
  users and groups (passwords are checked against the Directory, not copied).
- Repo contract as the other service repos: `service.yaml`, `bin/service`,
  `integration/opstend/adapter.yaml`, tests, signed images built in CI, Apache-2.0.
- Panel: sign-in applications (published names and their groups), people and groups with
  their source, last sign-ins, guests (add/remove), second factor reset.

### Part D: panels (OpsTend standard "panel v1")

- An adapter may have a `panel:` section: pages with a title; each page has sections of
  fixed types: `facts` (label → value), `table` (columns, rows, row actions), `form` (JSON
  Schema draft 2020-12 for the input, current values), `actions` (buttons), `link` (the
  service's own interface, only through a publication). Texts are given per language in
  the adapter (`texts: {en: {...}, de: {...}}`), English required, fallback English.
- **Data and actions are adapter actions**: commands run in the service's container (as
  `actions:` today) that read JSON on stdin and write JSON on stdout, with a fixed
  envelope (`{format: 1, data|result|error}`), size and time limits. Reading commands
  (`read: true`) run directly for viewers; changing ones become a job `panel.action` with
  a preview (the service's `--preview` gives the effect text), approval by the role the
  panel names (operator or admin; never lower than OpsTend's own rule for the category),
  audit and the result shown. A result field marked `secret` is shown once and never
  stored.
- OpsTend renders only these section types, escapes every text, validates input against
  the schema before running anything, and never follows a URL from a panel except to a
  publication of that same application.
- The navigation lists each running application with a panel under its slot (system
  services) or under Applications; a service without a panel looks as today.
- Published for builders: `docs/reference/panels.md`, the JSON Schema of the `panel:`
  section, and `opstend panel check <adapter.yaml> [--run <workload>]`, which validates a
  panel and, against a running workload, runs every read command once.
- A panel can also be added for a service OpsTend does not run? Not in v1 (builder may
  note it as later work).

### Part E: Directory panel (grethel-labs/directory)

- The Directory today is a VM (FreeIPA) OpsTend does not run. The directory repo ships a
  small **directory-panel** application (container) that OpsTend runs next to it and that
  provides the panel commands against FreeIPA's JSON-RPC with OpsTend's Directory account
  (PR #295): people (list, add with a one-time first password shown once, lock, unlock),
  groups (list, add/remove members), DNS records of the zone (list; those OpsTend made are
  marked), enrolled hosts, status (replication, CA, counts).
- The planned custom "Directory page" of docs/design-directory.md part 6 is replaced by
  this panel; that program is told so.
- The Directory slot offers identity its bind account through `client-key-add` (an LDAP
  system account per client), made by this application.

### Part F: small fixes (OpsTend)

- External node name: the entry host list and every host label use the node's OpsTend
  name, with the provider's host name only as detail.
- An application with port 80/443 on the entry host: its ports are published on other
  host ports, the entry reaches it directly; the install no longer refuses it.
- Advisories job "Mirror Ubuntu": find why it fails every 10 minutes and fix it in the
  advisories service or OpsTend, whichever is at fault; failures back off.

### Part D, version 1.1: elements and drawings (2026-12-23)

- Every part of a panel page is an element of the
  [element system](design-element-system.md): `panel/<page>/<section>/<row or field>`.
- A section may carry an `id`; without one its place on the page counts. `opstend panel
  check` reports an `id` used twice on a page.
- A table may say `draw: flow` or `draw: timeline` and which columns name a station
  (`name`, `note`, `by`, `when`). The page draws the rows above the table.
- Both are fields, not new section types. An earlier version refuses an adapter file that
  uses them (`opstend panel check` says which version is needed) and reads stored adapters
  strictly in places, so an adapter that uses them waits until every node has the feature
  `panel-1-1`. The standard is [panels](reference/panels.md#version-11).

## Constraints

- Code and comments in English; every user text in de/en/fr/it/es with tests; docs
  updated in all languages where pages exist; no lab names or addresses in public repos
  (use 192.0.2.x/198.51.100.x/203.0.113.x).
- Lab facts (not for commits): entry node on a public server behind the VPN hub on the lab server;
  Directory VM behind a hand-made host firewall on the lab server that drops forwarded traffic
  into its network — identity on the lab server reaching LDAPS needs an accept rule, which the
  owner must approve.
- New behaviour on nodes is gated by node features, as with `udp-passages`.
- Releases and tags of grethel-labs repos need the owner's OK; merges after green CI do not.

## Order and testing

A (any target, layer 4) → D (panel standard) → C (identity) + B (sign-in at the entry) →
E (Directory panel) → F alongside. Each part: tests, PR, merge on green, release, then live
on the owner's cluster: a guest port published at a sub-domain of the external node with
sign-in through identity with a Directory account, refused for a person outside the
group, a layer-4 publication, the Directory panel adding and locking a test person — and
everything test-only removed afterwards. The end-to-end check is the tabletop service's
web interface on a home node under a sub-domain of the external node, behind sign-in.

## Calls made by the builder

- Panel data and actions run as commands in the service's container (existing adapter
  `actions`), not over HTTP: no extra port or key; services OpsTend does not run get no
  panel in v1.
- The forward-auth contract is generic (Caddy `forward_auth`), so another identity
  provider (Authelia, oauth2-proxy) can fill the slot with the same three actions.
- Layer-4 publications use nftables on the entry host, not a Caddy plugin.
- The Directory panel is a small container of the directory repo, because the Directory
  itself is a VM OpsTend does not run.
