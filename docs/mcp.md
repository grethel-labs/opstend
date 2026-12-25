# OpsTend for AI programs (MCP)

OpsTend is a **Model Context Protocol** server. Other AI programs, such as coding
assistants, chat apps or your own agents, can look at the whole fleet, ask Zorec, and
prepare changes. Zorec itself uses the same tools.

One address serves both generations of the protocol: the stateless **2026-07-28** and the
earlier ones that begin with `initialize` (2025-11-25, 2025-06-18, 2025-03-26 and
2024-11-05). The transport is Streamable HTTP at `https://<node>:8443/mcp`, on every
controller.

## Connect

1. **Settings → API → New token**, *For*: **An AI program (MCP)**. Choose *Look only*,
   or *Look and prepare changes*.
2. Copy the token (shown once). The same dialog shows ready-made commands, for example
   for Claude Code:

   ```sh
   claude mcp add --transport http opstend https://opstend.example:8443/mcp \
     --header "Authorization: Bearer ot_…"
   ```

3. Let the program trust OpsTend's certificate (below).

### The certificate

OpsTend's web certificate is self-signed. A browser asks once; a program refuses until
it is told to trust the certificate **and** the certificate names the address used.
Download it under **Settings → API**, or take `/etc/opstend/tls.crt`. Programs based on
Node read it from `NODE_EXTRA_CA_CERTS=/path/opstend.crt`; others have their own setting.
Trusting it trusts only this one certificate; it cannot sign others.

Installations made before this version name only the machine's host name. The same page
says when the address you use is not named, and how to renew:

```sh
sudo opstend web-certificate --renew --address 192.168.1.10
sudo systemctl restart opstend
```

Browsers and programs that trusted the old certificate must then trust the new one.

## What an AI can and cannot do

| It can | It cannot |
| --- | --- |
| Read the state of systems, VMs and containers, applications, backups, network, security findings, updates, jobs, events and the cluster | Approve or reject any job, its own included |
| Ask Zorec, or hand it a task ([Zorec in other agent systems](agents.md)) | See or set a password, key or any other secret |
| With *prepare*: prepare jobs for applications, including non-secret settings, installing from the catalog, choosing the household's entry for a service and taking changed entries over, outbound allowlists and group-protected HTTPS publications. Prepare jobs for VMs and containers, update rollouts and network fixes. They wait until a person approves them. A separate [host management grant](#manage-hosts) can authorize host changes | Enter application credentials, bind a person's own entry, manage users or tokens, open consoles, change system settings |

These rules do not depend on the model behaving well:

- An AI access works **only** on `/mcp` (and on `/a2a`, [Zorec as an A2A agent](agents.md)).
  The REST API refuses AI sessions at the human approval endpoints.
- Each tool is a REST request made with the rights of that access, so the same checks
  apply as in the web app. An AI session never has more than the operator role, and the
  routes that approve refuse it even if a tool for them were ever added.
- Every call is in the audit log, with the access's name; prepared jobs say they were
  requested by `ai:<name>`.
- Revoking the access (Settings → API) ends it at once, on every node.

**Text from your fleet is untrusted.** Names of devices, containers and services come
from the network and may contain text written to steer a model. OpsTend tells the
program to treat results as data, but cannot make another program obey. The rules above
limit what a misled model could do through OpsTend. Each call needs the access’s
permissions, and automatic host changes need a grant for that operation and exact target. What that program does with its **other** tools is outside
OpsTend's control, so give it only what it needs, and read a prepared job before you
approve it.


## Manage hosts

An administrator can add a **Host management grant** when creating an operator API
token or AI access in **Settings → API**. Each grant names the operation and its exact
target. Use the SSH address for `add` and the cluster node ID for `edit` or `remove`.
Editing can change the OpsTend node name and controller eligibility. Removing a node
revokes its cluster membership.

Send the request to the cluster leader via `POST /api/cluster/host-changes` with an API
token or use `prepare_host_change` over MCP with AI access. The same grant can be used
with Zorec via `ask_zorec` over MCP or `POST /api/zorec/agent` with an API token,
with `prepare: true`. Each operation returns a job and its state. In **Full automation**
the policy can authorize the job within the maintenance window, budget and kill switch.
Otherwise an administrator approves the preview in OpsTend.

For Linux onboarding, an administrator submits the verified SSH fingerprint, the
target token's ID, and the SSH credentials to `POST /api/onboarding/bootstrap` over HTTPS.
Use the returned `credential` reference in the add request. The reference is bound to
that token and address, is kept on the leader for 30 minutes, and is consumed at
installation. If the leader changes or the approval or window takes longer, stage
the credentials again and submit a fresh request.

## Maintain installed applications

In **Settings → API**, an administrator can give an operator token an application
maintenance grant. Each grant names the installed application and one of `start`, `stop`,
`restart` and `backup`. The grant follows that installation on its current host. Its token
can read fleet information and request the granted operations. A `configure` grant also names
each allowed non-secret setting. A configuration request supplies those names and typed values
in `settings`. The configuration is tried on a copy before being applied and read back.

Call `request_application_operation` over MCP or `POST /api/application-operations` with
an API token. Send the exact `application` ID, `operation` and a `request_id`. Retrying the
same request with its ID retrieves the same job. Zorec can use the grant from `ask_zorec`
or `POST /api/zorec/agent` with `prepare: true`.

In **Full automation**, the current grant, budget, maintenance window, kill switch and
backup rule govern execution. A request outside the permitted automatic budget waits for
a decision. Read the resulting job to see its state and confirm the application outcome.

## Zorec uses the same tools

With a model that can call tools, Zorec looks facts up itself through this server,
inside OpsTend, instead of receiving a copy of the fleet state with every question. Under
each answer it names what it looked up. It never has more rights than the person asking,
nor more than an operator.

- A change is only offered as a **button**. Pressing it prepares the job in **your** name,
  and it waits for your approval like any job.
- Acting in the app (opening a page, pointing, filling a field, drawing) and proposing
  shell commands are tools of Zorec's own; which commands run without a click is still
  decided by your settings.

For a failed publication, Zorec can compare the application's network policy with its
adapter, look up the failed job, and check the same group in FreeIPA and at the sign-in
provider. A proxy probe compares direct HTTPS and HTTPS through the outbound proxy
from the application's Podman network. Whether the application uses the proxy depends
on its client. Where the sign-in adapter reports Directory
synchronization, Zorec can read its status.

Zorec can offer an administrator a button to create a missing, empty FreeIPA group.
It can also prepare an outbound allowlist change or retry a failed protected publication
with its original group and address restrictions. The job still needs approval in OpsTend.

This needs a model that supports tool calling, served over an OpenAI-compatible API,
Ollama or the Claude API, with a context window of at least 16,000 tokens (set it in
**Settings → Zorec & AI**). Otherwise, and for command-line subscriptions, Zorec works as
before: a compact copy of the fleet state goes with the question.

Zorec and MCP clients can use software discovery to compare catalog entries and
look up public GitHub repository metadata for a supported generic category. The
local text filter stays on OpsTend. The returned license and maintenance signals
describe the repository metadata. The security checks for an exact installation
artifact happen separately.


## Tools

Names, descriptions and input schemas come from the server (`tools/list`); the list
depends on the access's rights. Tools whose names start with `prepare_` submit a job. Each job requires
human or server policy authorization. Tools that return lists take `search` and `limit`. Very large results are cut, and
say so. The list lives in one place, `src/opstend/ai_tools/catalog.py`.

### Subscriptions

`list_subscriptions` says who has an entry and what uses it, never a value.
`prepare_subscription_binding`, `prepare_application_install` and
`prepare_subscription_follow` prepare the same jobs as the pages; a password or key is
never a parameter. A person's own entry is bound only when that person, or an
administrator, presses the button Zorec offers; an AI that tries itself is refused.
`read_password_manager_now` reads at most once a minute. Disconnecting the password
manager is an administrator's, so only Zorec offers it, to an administrator. Connecting,
setting and removing entries and adding a service stay on the page; Zorec opens it.

## Tested

On 30 November 2026, in the test suite and on a lab machine with certificate checking
on: the official Python library 2.3 in the current protocol (2026-07-28) and in its
earlier mode (2025-11-25), and the library 1.30 (2025-11-25); the four earlier protocol
versions in the test suite. Other MCP programs were not tried.
