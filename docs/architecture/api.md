# Access: HTTP API, files, command line, other programs

## 1. Purpose

Every kind and operation is described once; page, command, file format and tool are derived from it.
People and programs use the same HTTP API, checks, previews and errors.
The layer translates and never decides.

Related: [kernel.md](kernel.md), [web.md](web.md), [zorec.md](zorec.md), [repo.md](repo.md).

## 2. Objects

This area owns no kind. It gives two kinds a use, and keeps four records.

| Use of a kind | Fields | Writer |
| --- | --- | --- |
| `Opening` with `side: identity` ([security.md](security.md) 2): an **access** of a program | `subject: program, name, holder` (Person), `client: key / mcp / a2a / cli`, `rights[]`, `reason, until, from_networks[]`; status `last_used, dormant, used_orders` | order |
| `ExternalSystem` with the built-in driver `git`: a **file source** | `address, branch, path, mode: show / restore / lock, prune, signers[], access` (reference); status `commit, deviations[], last_order` | order |

| Record | Content | Life |
| --- | --- | --- |
| Session | person, device, factor, last activity | until its end |
| Short token | access, rights, end; HMAC-SHA-256 | 10 minutes |
| Idempotency entry | key, digest of the content, answer | as long as its order, otherwise 24 h |
| Personal settings, draft key | see [web.md](web.md) 2 | person |

The secret of an access is 256 random bits with the prefix `ot2_`, shown once; only its SHA-256 is stored.
**Right:** `{kinds[], names[] or labels or site, verbs[]}` with verbs `read`, `operate`, `configure`, `approve`, `reveal`, `console`. Roles are named sets of them. An access can hold only the first three; MCP and A2A only `read` and `operate`.

### 2.1 Description of a kind

`contracts/kinds/<area>/<kind>.yaml`, validated in the gate and by `opstend-kit check`:

| Part | Fields |
| --- | --- |
| Kind | `kind, area, page` (one of the ten areas), `meaning` (text id), `spec` and `status` as JSON Schema |
| Field additions | `shape: measure / state / history / relation / text / change / effects`, `unit, of, usual {from, days}, better, reads, leads_to, original, ref, secret, observed`, `ai: none / tighten / full`, `sees: all / admins` |
| Conditions | `type, reads, helps` |
| Columns | `path, prio` |
| Operations | `name, class, needs` (verb), `input, output, effects[], risk_floor, repeat, undo {kind, until}` or a reason why not, `gesture, person_only, verbs, asks` |
| Texts | ids in the area's `texts/`, five languages; foreign packages at least English |

```yaml
operations:
  restart: {class: change, needs: operate, effects: [interrupts], risk_floor: light,
            repeat: safe, undo: {kind: none, why: undo.not_needed},
            verbs: application.restart.verbs, asks: application.restart.asks}
```

| Class | Meaning | Result |
| --- | --- | --- |
| `read` | stored state | answer |
| `ask` | looks at the real system, leaves nothing behind | answer |
| `change` | alters something | order |
| `stop` | only towards safety: halt, tighten, revoke | at once, with audit entry |
| `self` | only the caller's own view | answer |

**Derived at build time:** OpenAPI 3.1, file schemas, TypeScript client, Ansible modules, reference pages. **At run time**, from `GET /types`: command line, standard page, map, MCP tools, Zorec.
A description is refused if a value lacks unit, reference or source, or an operation right, class, effect or undo.

## 3. Ports

Needed: `Kernel` ([kernel.md](kernel.md) 3.4) · `authorize`, `person_of` ([identity.md](identity.md) 3.4) · `redactor` ([secrets.md](secrets.md) 3.4) · `open_stream` for consoles ([agent.md](agent.md) 3.1) · Zorec's runs ([zorec.md](zorec.md) 3).

### 3.1 Routes

Base `/api/v2`, JSON, TLS 1.3. `{kind}` is the plural in lower case (`applications`), `{name}` a name or `uid`.

| Route | Input → output |
| --- | --- |
| `GET /{kind}` | `limit` (100, at most 500), `cursor, sort, q`, columns, labels → list with `position`, `freshness` |
| `GET /{kind}/{name}` | → object; `ETag` is the `revision` |
| `POST /orders:preview` | `changes[]` → preview with five lines, risk, `plan_digest`. Stores nothing |
| `POST /orders` | the same, `Idempotency-Key`, `confirm? {plan_digest, proof}` → `202`, one order |
| `PUT, PATCH` (RFC 7396)`, DELETE /{kind}/{name}` | with `If-Match` → `202`, order with one change |
| `POST /{kind}/{name}:{operation}` | input of the description → answer, or `202` with an order |
| `POST /orders:challenge` | `orders[] {id, plan_digest}` → one challenge and what it covers ([formats.md](formats.md) 3.2, 5), `expires`, `silent[]`. Only on the signing name (4.2) |
| `POST /orders:approve` | the same list, `proof?` → result for each order; one that changed is skipped and shown |
| `POST /orders/{id}:schedule` | `now / in_window / at` → order |
| `GET /expiring` | `days` (30) → accesses, rules, openings and powers that end soon; extending the chosen ones is one order |
| `POST /orders/{id}:decline` | `answer: not_now / never / differently, reason?` |
| `POST /orders/{id}:cancel, :resume, :go_back, :accept_as_is, :undo` | → order. Ending a running one needs a person |
| `GET /graph` | `map, focus, depth` → nodes, edges, nesting, amounts; for map **and** list |
| `GET /types`, `/types/{kind}` | → what this fleet can do now |
| `POST /can` | operation, at most 500 targets → `{ok: true / false / null, reason, remedy}` each |
| `POST /simulate` | level or rule, days → questions more or less |
| `GET /watch` | `kinds, since` → events |
| `GET /setup` | → open steps, each **measured** by its area, with the operation that helps |
| `GET, PUT /me/…` | settings, draft key, sessions, own accesses; `/me/services` lists what the person may open, also for start pages |
| `/runs, /conversations, /knowledge` | passed on to Zorec |
| `POST /signals` | alarms of Alertmanager or a CloudEvent, with an access → `Finding` |
| `GET /health` | without sign-in, only `ok` |

`POST /orders` with a `plan_digest` that no longer fits answers `conflict/changed_since_plan` with the new preview; nothing has happened.
`proof` is a `Proof` ([contracts.md](contracts.md) 1), made by one passkey touch or the command line: over an `approval`, ledger entries, a once-proof, or the last two `joint`. Without `confirm` the order waits. The person clicks once; the client submits, fetches the challenge, signs and approves.

### 3.2 Errors

`application/problem+json` with the members of C-6 and `order`. `title` says what, `detail` why, both from `text_id` and `params`, in the language of the account, else of `Accept-Language`. `type` is `urn:opstend:error:<kind>[:<sub>]`.

| Member | Form |
| --- | --- |
| `params` | map of at most 16 names to short texts, the values of the placeholders |
| `undone[]` | `{text_id, params, complete}`; `complete: false` names something that stayed changed. An empty list means that nothing had been changed |
| `next[]` | `{who: person / administrator / program / system / nobody, text_id, params, operation?, target?}`; first the best way out. Never empty: [results.md](results.md) 2 |
| `fields[]` | `{pointer, kind, text_id, params}` |
| `retry_after_s` | seconds, same value as the header `Retry-After` |

Requests are strict; a client reads answers with the type that keeps unknown fields (C-3).

| Kind | HTTP |
| --- | --- |
| `invalid`, `unsupported` | 422 (unreadable body 400) |
| `denied` | 401 not signed in, 403 otherwise |
| `needs_approval` | 403 |
| `not_found` / `gone` | 404 / 410 |
| `conflict` | 412 with `If-Match`, else 409 |
| `too_old`, `aborted` | 409 |
| `busy` | 429, with `Retry-After` |
| `rejected` | 502 |
| `unavailable` / `timeout` | 503 with `Retry-After` / 504 |
| `failed` | 500 |

**Sub-kinds.** Those of kernel and agent stand in [kernel.md](kernel.md) 3. The areas add:

| From | Sub-kinds |
| --- | --- |
| this area | `denied/missing_right`, `denied/person_only`, `denied/managed_by_file`, `denied/signing_name_required`, `gone/watch_expired`, `conflict/key_reused`, `busy/rate_limited` |
| net | `conflict/address_in_use`, `conflict/name_taken`, `denied/would_lock_out`, `denied/bypasses_sign_in` |
| identity, secrets | `rejected/challenge`, `unavailable/sealed`, `unavailable/secrets`, `denied/credential_missing`, `denied/not_allowed`, `conflict/in_use` |
| devices | `rejected/credential`, `rejected/interface_changed`, `unsupported/no_timer`, `failed/unexpected_answer` |
| storage, backup | `unsupported/no_snapshot`, `failed/repository_damaged` |

An object the caller may not see is `not_found`.

### 3.3 Events

One stream per client over SSE, each event a CloudEvent 1.0 in JSON. The SSE `id` is the store position; `Last-Event-ID` continues. A position that is too old gives `gone/watch_expired`, and the client reads everything again.

| `type` after `dev.opstend.` | Content |
| --- | --- |
| `object.changed`, `object.deleted` | object or head, filtered by the rights of the receiver |
| `order.progress` | order, step, text id, estimate |
| `observation` | measured value, **without** `id` |
| `bookmark` | complete up to this position; at least every 30 s |
| `session.ended`, `rights.changed` | the client empties itself |

Outside receivers get the same events as webhooks signed after Standard Webhooks, with five attempts and then a `Finding`. WebSocket carries only consoles.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Submit, approve | `safe` with the same key | – | cancel, undo |
| Create an access | `read_first`; the secret cannot be shown again | secret shown | revoke |
| Revoke an access | `safe` | none | create a new one |
| Apply files, one commit | `safe`: the commit is the key | as its changes | undo of the order |
| Connect a file source | `read_first` | – | remove; objects stay |

### 4.1 Signing in

| Client | Way |
| --- | --- |
| Browser | session in a `__Host-` cookie, `HttpOnly`, `SameSite=Strict`; changing requests need the header token and an own `Origin`; no token in JavaScript |
| Command line | OAuth with PKCE; without a browser device code (RFC 8628); on a server the local socket with the identity of the process |
| Automation | secret of the access exchanged for short tokens; using it directly can be switched on per access |
| MCP, A2A | OAuth with RFC 9728 and RFC 8707, or the secret of the access |
| Zorec | RFC 8693: token of the person with `act` |

Every check looks up the access and its holder, so a revocation works at once. Effective is always the intersection of holder and access. Unused for 90 days it is dormant; a person wakes it.
Creating or widening an access is a large opening and `serious`. It ends after 90 days by default, after 12 months at most.
Limits per access: 600 requests a minute, 5 open streams. Refused sign-ins, tokens and unknown routes are logged and slow the address down.

### 4.2 Orders of programs

An order of a program waits for a person, or runs by a `Rule` whose `holder` is this access. `approve` and `decline` refuse every access with `denied/person_only`; so do `reveal` and `console`. An access may set a halt up to level `changes`, a person any.

**Approval link.** A notification may carry a link for one order, one person and four hours, usable once. It opens a page with the five lines; only the button there approves. It is off by default; switching it off deletes its key, so every open link is void at once. It works without sign-in for `noticeable` orders with a trial. `serious` orders and updates without a trial lead to sign-in and passkey.

**Signing name.** Proofs are signed only under `sign.<zone>` ([net.md](net.md) 4.2). Under a published name the page shows, and approves up to `noticeable`; a `serious` approval answers `denied/signing_name_required`, and `next` leads to the same order under the signing name, from outside over the VPN. The command line is the other way. The two names share no session.

**Locked persons.** If the approver of a waiting order is locked, the order goes back to `waiting(person)` and says why.

### 4.3 Files and Git

- A file is a list of `{kind, name, spec}`. Secrets are references. `export`, `diff` and `apply` are the same for a folder and for Git.
- OpsTend fetches with a read key and never writes to the repository; it offers a deviation as a patch.
- One commit is one order with a complete preview, `origin: program`, requested by the file source. A rule or a person decides.
- An object belongs to at most one source, and only with the fields that stand in the file. Everything else stays editable.
- Deviation: `show` (default), `restore` (proposes an order), `lock` (a click is `denied/managed_by_file`). A person may always override with a reason; it appears as a deviation.
- A missing object is proposed for removal only with `prune: true`; data is never removed this way.
- A broken file changes nothing, and the source shows the line.

### 4.4 Command line

| Group | Commands |
| --- | --- |
| Fleet | `login, logout, get, explain, do <operation>, apply, diff, export, orders, approve, decline, undo, logs, console, ssh, setup, ask` |
| Short forms | `restore <application> --at yesterday`, `halt`, `release` |
| This server | `opstend local …`: status, why, ledger, log, start, stop, rollback, detach, attach, rebuild ([agent.md](agent.md)) |
| Trying out | `demo` with invented data, clearly marked; online: [documentation.md](documentation.md) 3 |

Output: table, JSON or YAML. Exit codes: 0 done, 1 failed, 2 wrong input, 3 waits for approval, 4 not reachable. `do` shows the five lines and asks once; without a terminal it needs `--yes`, which never covers `serious`. `approve` computes the content itself from the objects and signs with the ML-DSA key of the person: the second way for large openings.
`setup --apply <file>` runs the same setup without questions.

### 4.5 MCP and A2A

Both sit in `edge/mcp` and work without Zorec, except `ask_zorec`.

| | MCP | A2A 1.0 |
| --- | --- | --- |
| Address | `/mcp`, streamable HTTP | `/a2a`, card at `/.well-known/agent-card.json` |
| Versions | 2026-07-28, 2025-11-25, 2025-06-18, 2025-03-26, 2024-11-05 | JSON-RPC binding |
| Offers | one tool per area in the profile of [zorec.md](zorec.md) 3.3, analyses, `ask_zorec` | Zorec as an agent |
| Long work | progress messages, tasks | a task is a run: survives restarts, streams its steps |
| Question back | `input_required` | `input-required` |

- `ask_zorec` takes at most 20 questions in 5 minutes per access, then `busy/rate_limited`. The same `request_id` (12 to 80 characters) returns the same answer.
- An approval is never asked through these ways; the answer carries a link.
- The card, read without sign-in, says only name and version.
- The switch "work for other AI agents" turns Zorec off for programs; the tools stay. Every call is in the audit log with access, tool and target.
- Ready connections (skill package, connector for issue systems) are generated from the same descriptions.

## 5. Invariants

| No. | Invariant |
| --- | --- |
| API-1 | Every kind and operation is reachable by page, command, file or tool, or the description says why not |
| API-2 | No answer has an error without `kind`, `text_id`, `undone` and a filled `next` |
| API-3 | The same `Idempotency-Key` with the same content gives the same order, also after a change of leader |
| API-4 | A preview changes nothing, stores nothing and is not an order |
| API-5 (security) | No access of a program approves, reveals a secret or opens a console |
| API-6 (security) | No secret of an access is stored or logged, only its digest |
| API-7 (security) | After a revocation or lock the next request is refused |
| API-8 (security) | A changing browser request without own origin and header token is refused |
| API-9 (security) | Lists, events, graph and errors never show that a hidden object exists; nor does the agent card |
| API-10 | A client that missed events notices it |
| API-11 | No input, however wrong, gives a 500 answer. A 500 is always a `failed` that names its operation and what was undone |
| API-12 (security) | Opening an approval link changes nothing |
| API-13 (security) | Under a name the outer gateway serves, no route gives a challenge or accepts a proof |
| API-14 (security) | No order starts on the approval of a person who is locked at its start |
| API-15 | A route, tool or format is removed only 12 months after its answers named the end |

## 6. Patterns

P2 · P5 · P7 · P9 · P13 · P18 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 1 | description without unit, class or undo; operation without tool or reason; hand-written route outside the list |
| 2 | derived outputs agree; rights intersection with random sets; file ownership of fields |
| 3 | connection lost after `POST /orders`; commit applied twice |
| 4 | wrong values for every field, none gives a 500; a fault planted behind each operation gives a complete `failed`; an answer with unknown fields survives reading; comparison with the last release; recorded requests of 1.x; all MCP versions |
| 6 | leader change during submit and watch; old position |
| 9 | approval from a phone; expired session; one confirmation for three servers and for a list with one changed order; way from the published to the signing name and back |
| 10 | foreign origin, challenge and proof under the published name, approver locked before the window opens, access sets halt `everything`, stolen link used twice and after switching off, access tries every operation of class `change`, hidden names in errors, oversized body, forged short token |
| 11 | 200 clients watch 10,000 objects; 500 targets in `can` below 300 ms (unproven) |
| 12 | program tries to approve through `ask_zorec` |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N0 | description format, errors, generator, client |
| N1 | routes, events, sessions, command line, approve and undo, `setup --apply` |
| N2 | watch and idempotency across controllers |
| N4 | accesses, short tokens, sign-in through the sign-in service, signing name, Git source, approval links, webhooks, `signals` |
| N5 | proofs of the command line, simulation |
| N6 | MCP, A2A, Ansible modules, map data complete |
| N8 | routes of 1.x |

## 9. Limits

- Whoever holds the secret of an access has its rights until it is revoked.
- Whoever controls the outer server can misuse an open session there up to `noticeable`, but gets no signature.
- An approval link proves the mailbox or phone, not the person; so it stops at `noticeable`.
- Modules for Terraform or OpenTofu are not included.
- Routes and tokens of 1.x keep working for at least 12 months after the takeover, translated into the new ones, with the headers `Deprecation` and `Sunset`. An operation without a counterpart answers `gone` and names the new way.
