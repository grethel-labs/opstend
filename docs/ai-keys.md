# People's own API keys for the AI models

The fleet's own AI models can be used from outside – by apps, coding tools or Home
Assistant – with an API key each person makes for themselves. Who may have one is
decided in the Directory; a key works only as long as its owner may have it.

## Who may have keys

- Members of the Directory group **`ai`**, of the groups mapped to the role `ai`, or of
  the groups mapped to OpsTend's administrators (for example `opstend-admins`, `admins`).
  Membership through another group counts.
- People who sign in to OpsTend through the identity provider (OpenID Connect) with their
  Directory account. Local OpsTend accounts are not in the Directory and get no keys; the
  page says so.

OpsTend makes the group `ai` when it makes its own account in the Directory. On an
installation whose account is older, the system job **Make the group ai in the
Directory** makes it once (policy category `system`). A group of that name that exists
already is left as it is.

## The role `ai`

Map the group under **Settings → Accounts → Sign in with your identity provider**,
**Groups that only make AI keys** (for example `ai`). A person whose groups give only this
role sees **My API keys** and **Account**, nothing else: the API, the live stream, MCP and
the consoles refuse everything else with 403, and API tokens of such a person open
nothing. A person with another role finds the same page as **My API keys** in the menu.

## The page "My API keys"

- **New key:** a name (what the key is for). The key starts with `gwp_` and is shown
  **once**; copy it then. OpsTend never keeps it, and the AI gateway keeps only a slow
  hash.
- **Your keys:** name, made, last used, requests today, and **Revoke**.
- **Administrators** also see every person's keys (**Show everyone's**) and can revoke
  them.

OpsTend keeps of each key its id at the gateway, the person, the name, when it was made
and by whom. Making and revoking a key is written to the audit log, without the key.

## Revoked when the membership ends

The leader asks the Directory about every person with a key **at least every four
minutes**. Who is no longer in an allowed group, is locked or no longer exists loses
**every** key at once, with a line in the audit log (`ai_key.revoke_person`). The check
runs at once when OpsTend makes the change itself: a change through an application that
manages people (the Directory panel: removed from a group, locked, deleted), or an
OpsTend account removed under **Accounts**.

A change made directly in FreeIPA is seen at the next check, so a key can outlive it by
at most about five minutes. While the Directory or the gateway cannot be asked, keys stay
as they are (the gateway keeps answering while OpsTend is away); after 15 minutes without
a check, the incident **Memberships of AI key owners cannot be checked** says so.

Revoking is not a job: like ending a session it only takes access away, and it must not
wait for an approval or a maintenance window.

## Reaching the models from outside

The AI gateway has a second port for this (`GATEWAY_PUBLIC_PORT`, 9447). It accepts
person keys only – not the shared key, not keys of applications – serves the
OpenAI-compatible API (`/v1/models`, `/v1/chat/completions`, …) for **local models only**,
limits each key (requests per minute, tokens per day) and has no management API and no
web pages. Subscription and cloud models are never reachable with a person key.

An administrator publishes it at the bottom of **My API keys**, **Reach from outside**,
under a name such as `ai.example.org`. That publishes only this port, through the public
entry with its certificate, **without** a sign-in page: a program cannot sign in on a web
page, and the gateway checks every key itself. The publication is a job you approve.
OpsTend refuses to publish the gateway's other ports to everyone without sign-in, and
refuses a sign-in page in front of the port for keys.

A program then uses `https://ai.example.org/v1` as its OpenAI address and the key as its
API key:

```sh
curl https://ai.example.org/v1/chat/completions \
  -H "Authorization: Bearer gwp_…" -H "Content-Type: application/json" \
  -d '{"model": "local:qwen4-35b-a3b", "messages": [{"role": "user", "content": "Hello"}]}'
```

## API

`GET /api/ai-keys` (`?all=true` for administrators), `POST /api/ai-keys {"name"}`,
`DELETE /api/ai-keys/{id}`, `GET /api/ai-keys/publication`; signed-in people in the web
app only, never with an API token. See [the API reference](reference/api.md). OpsTend
uses the gateway's management API `/admin/v1/person-keys` with the gateway's management
password.
