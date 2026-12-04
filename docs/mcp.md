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
| With *prepare*: prepare jobs for applications, VMs and containers, update rollouts and network fixes. They wait until a person approves them | Install applications or change their settings (these take passwords), add or remove machines, manage users or tokens, open consoles, change settings |

These rules do not depend on the model behaving well:

- An AI access works **only** on `/mcp` (and on `/a2a`, [Zorec as an A2A agent](agents.md)).
  The REST API refuses it, so there is no other route to the approval.
- Each tool is a REST request made with the rights of that access, so the same checks
  apply as in the web app. An AI session never has more than the operator role, and the
  routes that approve refuse it even if a tool for them were ever added.
- Every call is in the audit log, with the access's name; prepared jobs say they were
  requested by `ai:<name>`.
- Revoking the access (Settings → API) ends it at once, on every node.

**Text from your fleet is untrusted.** Names of devices, containers and services come
from the network and may contain text written to steer a model. OpsTend tells the
program to treat results as data, but cannot make another program obey. The rules above
limit what a misled model could do through OpsTend: look, and prepare jobs that a person
reads before approving. What that program does with its **other** tools is outside
OpsTend's control, so give it only what it needs, and read a prepared job before you
approve it.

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

This needs a model that supports tool calling, served over an OpenAI-compatible API,
Ollama or the Claude API, with a context window of at least 16,000 tokens (set it in
**Settings → Zorec & AI**). Otherwise, and for command-line subscriptions, Zorec works as
before: a compact copy of the fleet state goes with the question.

## Tools

Names, descriptions and input schemas come from the server (`tools/list`); the list
depends on the access's rights. Tools whose names start with `prepare_` only prepare a
job. Tools that return lists take `search` and `limit`. Very large results are cut, and
say so. The list lives in one place, `src/opstend/ai_tools/catalog.py`.

## Tested

On 30 November 2026, in the test suite and on a lab machine with certificate checking
on: the official Python library 2.3 in the current protocol (2026-07-28) and in its
earlier mode (2025-11-25), and the library 1.30 (2025-11-25); the four earlier protocol
versions in the test suite. Other MCP programs were not tried.
