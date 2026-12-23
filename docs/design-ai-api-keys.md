# Design: personal AI API keys and the model API on the public entry

Status: approved by the owner on 2026-12-19 ("Passt alles"). Not built yet.

## Why

The owner wants the fleet's own models usable from outside (apps, coding tools, Home
Assistant) through the external node (in the lab: a public server), without VPN. Who may
use them is decided in the Directory: members of the group `ai`, or of a higher group
(OpsTend's admin groups). Each person makes their own API keys in OpsTend; the public
API takes only these keys; a key works only while its owner is in one of those groups.
A person who is only in `ai` sees nothing in OpsTend but their API keys.

## Goals

- Directory group `ai`, made when the Directory (FreeIPA) is set up by OpsTend, and made
  on existing installations by an upgrade step. Allowed groups: `ai` plus the groups
  mapped to OpsTend's admin role (lab: `opstend-admins`, `admins`).
- New OpsTend role `ai` (below viewer: no fleet data), mapped from the group by the
  OIDC/LDAP sign-in like the other roles (`identity/oidc.py`: `ai=[ai]`).
- Page "My API keys" for role `ai` and above: create (name, shown once), list (name,
  created, last used, requests today), revoke. Admins also see every person's keys and
  can revoke them. A person with role `ai` only gets this page and their account page,
  nothing else (navigation, API and MCP refuse the rest with 403).
- Keys are **person keys** of the inference gateway, each bound to one person (the
  Directory user name) and made through the gateway's management API by OpsTend.
- The gateway gets a **second port for the public entry** that accepts person keys only:
  not the shared key, not app client keys, no management API, no web UI. It serves the
  OpenAI-compatible model API (`/v1/models`, `/v1/chat/completions`, `/v1/completions`,
  `/v1/embeddings` where offered) for **local models only** (subscription and cloud
  models are never reachable with a person key: sharing a subscription would break the
  providers' terms). Per key rate limit (requests per minute and tokens per day,
  settings with defaults) and an audit line per request (person, key name, model,
  tokens, status; never the prompt).
- OpsTend publishes only that port on the public entry, e.g. `ai.<domain>` (for example
  `ai.example.org`), **without web sign-in** (an API client cannot do the redirect),
  TLS by the entry, the gateway's own check of the key behind it.
- **Revocation within about 5 minutes (owner's choice a):** OpsTend checks the group
  membership of every key owner against the Directory at least every 5 minutes, and at
  once when it learns of a change itself (Directory panel: person removed from a group,
  locked, deleted; OpsTend account removed). A person no longer allowed, locked or
  missing: every key of theirs is revoked in the gateway, with an audit line. The
  gateway keeps answering while OpsTend is away (keys already valid stay valid until the
  next check).

## Non-goals

- No keys for groups or apps through this page (app keys stay as they are).
- No billing or quotas beyond the rate limits.
- No access to subscription or cloud models with person keys.

## Anti-goals

- The public port accepting any key that is not a person key.
- A key that outlives its owner's membership by more than one check interval.
- A person with role `ai` seeing fleet data.
- The key stored readable anywhere: the gateway keeps its slow hash only (as for client
  keys today, `gateway/clients.py`); OpsTend keeps name, owner, created, and the
  gateway's id, never the key.

## Interfaces (contract between the two builders)

Gateway management API (admin password, internal port only):

- `POST /admin/v1/person-keys {"person": "<user>", "name": "<label>"}` → `201
  {"id", "person", "name", "key": "gwp_…", "created"}`; the key is in this answer only.
- `GET /admin/v1/person-keys[?person=<user>]` → `{"keys": [{"id", "person", "name",
  "created", "last_used", "requests_today", "tokens_today"}]}`.
- `DELETE /admin/v1/person-keys/{id}` → `204`; `DELETE /admin/v1/person-keys?person=<user>`
  → `{"revoked": n}` (all of one person).
- Settings: `GATEWAY_PUBLIC_PORT` (off unless set), `GATEWAY_PERSON_RATE` (requests per
  minute, default 30), `GATEWAY_PERSON_TOKENS_DAY` (default 2,000,000).
- Person keys: prefix `gwp_`, 256 random bits, same hashing and constant-time compare
  as client keys, own store `state/persons.json` (0600), revocation effective on the next
  request without restart.

The OpsTend adapter of the gateway gains the public port (`exposure: public`-able) and
the two settings.

## Builders

- Gateway (inference repo): person keys, public port, scope local, rate limits, audit,
  management endpoints above, adapter, tests, README/docs.
- OpsTend: Directory group `ai` at setup and on upgrade; role `ai` and its restricted
  UI/API; page "My API keys" and the admin view; membership check job (every ≤5 minutes
  plus events); publishing the gateway's public port on the entry without sign-in;
  vendoring the gateway adapter; docs (EN + German operate docs).

## Live test (lab server + public server)

Test persons in the Directory: one in `ai`, one outside. In: sign in through
opstend.example.org, sees only "My API keys", makes a key, `curl
https://ai.example.org/v1/chat/completions` answers with a local model; a subscription
model is refused; the shared key and an app key are refused on the public host;
the rate limit answers 429. Then remove the person from `ai` in the Directory panel:
the key is refused at once; remove another person directly in FreeIPA: refused within
5 minutes. Outsider: cannot sign in to the page and has no key. Clean up the test
persons and keys afterwards.
