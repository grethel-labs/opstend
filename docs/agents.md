# Use Zorec from Hermes and other agents

Zorec, OpsTend's assistant, also works as an **infrastructure agent inside other agent
systems**. An agent such as [Hermes Agent](https://hermes-agent.nousresearch.com/),
Claude Code or Codex asks Zorec a question about your fleet, or hands it a task ("restart
photos", "prepare the security updates"). Zorec looks up the live state itself and
answers; the changes it proposes become **jobs that wait for your approval in OpsTend**.

Three published standards carry it, so most agent systems need nothing written for them:

| Standard | What OpsTend offers |
| --- | --- |
| [Model Context Protocol](mcp.md) (MCP) | The tool `ask_zorec`, next to OpsTend's own tools, at `https://<node>:8443/mcp` |
| [Agent2Agent](https://a2a-protocol.org/) (A2A) 1.0, JSON-RPC binding | Zorec as an agent: Agent Card at `/.well-known/agent-card.json`, messages at `/a2a` |
| [Agent Skills](https://agentskills.io/specification) and [Agent Plugins](https://agent-plugins.org/specification) 1.0 | The skill `opstend` (when to ask Zorec, how to hand it tasks, the approval rule), packed as a plugin |

## What an outside agent can and cannot do

Everything goes through an **AI access** (Settings → API). The access decides, not the
agent:

| It can | It cannot |
| --- | --- |
| Ask Zorec, who sees what the access may see | See more than the access: a look-only access gets a look-only Zorec |
| With an access that may prepare changes: hand Zorec a task; the jobs it prepares are listed with a link | Approve jobs directly; only a person or the server policy can authorize execution |
| Use OpsTend's other tools over MCP ([list](mcp.md#what-an-ai-can-and-cannot-do)) | Open consoles, run shell commands, act in the web app, or see secrets: Zorec has none of these when another agent asks |

- **Approval.** Jobs prepared by an agent are requested by `ai:<access name>`. A person
  approves them in OpsTend. With Full automation, the server policy can authorize a
  [scoped host operation](mcp.md#manage-hosts). Approving routes refuse AI sessions.
- **Your model and its limits.** Zorec answers with the model chosen under **Settings →
  Zorec & AI**. Fleet data leaves your network only if *Use providers outside my network*
  is allowed; otherwise a model outside your network is not used and Zorec answers with
  rules. The outside agent never chooses Zorec's model.
- **Limits.** One AI access may ask Zorec at most 20 questions in 5 minutes (HTTP 429
  after that). Each question can cost your model many tokens.
- **Records.** Every question is in the audit log as `zorec.agent`, with the access, the
  protocol, the question, the jobs it prepared and the model that answered. The name the
  program gives itself is recorded too (`agent`); it is the program's own word, the
  access is what is proven. Every tool call is recorded as `ai.tool` as before.
- **Off switch.** **Settings → Zorec & AI → Work for other AI agents** turns Zorec's
  answers to other programs off; OpsTend's own tools keep working. Revoking the access
  ends everything at once, on every node.

## Hermes Agent

Tested with **Hermes Agent 0.23.3** (released 20 November 2026).

1. **Settings → API → Agent systems → Connect Hermes Agent.** Choose *Look only* or *Look
   and prepare changes*. OpsTend creates an AI access named `hermes` for 90 days and shows
   the steps below with your address and the token filled in.
2. Put the token into `~/.hermes/.env`:

   ```sh
   OPSTEND_TOKEN=ot_…
   ```

3. If OpsTend uses its own self-signed certificate, save it as `~/.hermes/opstend.crt`
   (the dialog has a download button).
4. Add to `~/.hermes/config.yaml` (also in the repository:
   [`integrations/hermes/config.yaml`](https://github.com/grethel-labs/opstend/blob/main/integrations/hermes/config.yaml)):

   ```yaml
   mcp_servers:
     opstend:
       url: "https://opstend.example:8443/mcp"
       headers:
         Authorization: "Bearer ${OPSTEND_TOKEN}"
       ssl_verify: "${HOME}/.hermes/opstend.crt"   # leave out for a trusted certificate
       timeout: 300
   a2a_agents:
     zorec:
       url: "https://opstend.example:8443"
       auth:
         type: bearer
         token: "${OPSTEND_TOKEN}"
       timeout: 300
       capabilities: [infrastructure, operations]
   ```

5. Install the plugin with the skill, then start a new Hermes session:

   ```sh
   mkdir -p ~/.hermes/plugins
   curl -fsSL https://github.com/grethel-labs/opstend/releases/download/v<version>/opstend-hermes-plugin.tar.gz \
     | tar -xz -C ~/.hermes/plugins
   hermes plugins enable opstend
   ```

   The plugin is a release file of OpsTend (in `SHA256SUMS`, which is signed). From a
   checkout: `cp -r integrations/hermes/opstend ~/.hermes/plugins/`.
6. Check: `hermes mcp test opstend` lists OpsTend's tools, `ask_zorec` among them.

Hermes then calls the tool `mcp__opstend__ask_zorec`, or, with its A2A tools turned on
(`hermes tools enable a2a --platform cli`), sends Zorec a message with
`a2a_call("zorec", …)`. Over A2A a conversation keeps its earlier turns.

**Certificates over A2A.** Hermes's A2A client trusts the system's certificate store and
has no setting of its own. With OpsTend's self-signed certificate, add it to the store of
the machine that runs Hermes (Debian and Ubuntu: copy it to
`/usr/local/share/ca-certificates/opstend.crt` and run `sudo update-ca-certificates`), or
give OpsTend a certificate that is trusted already. MCP is not affected: it uses
`ssl_verify`.

**Why the connection is not in the plugin.** Agent Plugins 1.0 forbids credentials in a
plugin, and its addresses cannot hold variables, while every OpsTend has its own address
and certificate. So the plugin carries the skill, and the connection is in Hermes's own
configuration, with the token in its secrets file.

**Hermes's own approval.** Hermes can ask you before each call to a server
(`trust: untrusted` on the `opstend` entry). OpsTend does not rely on it: a job waits for
your approval in OpsTend whatever Hermes does.

## Paperclip

[Paperclip](https://github.com/paperclipai/paperclip) runs "companies" of AI agents that work on issues. Zorec can be one of them:
people and other agents assign Zorec an issue ("Find out why Photos is unavailable and
restart it if the evidence points to a hung service"); Zorec looks at the live fleet,
and the answer, the job it prepared and its outcome come back into the issue. OpsTend keeps the
preview, the approval and the execution: **the AI access never approves, so a person approves
in OpsTend**.

Tested with **Paperclip 2026.1207.0** (release of 7 December 2026, npm `paperclipai@2026.1207.0`), the
`process` adapter, `local_trusted` private deployment.

1. **Settings -> API -> Agent systems -> Connect Paperclip.** Choose *Look only* or *Look and prepare
   changes*. OpsTend creates the AI access `paperclip` for 90 days and shows the steps with your
   address and the token filled in.
2. On the machine that runs Paperclip, put the token in a file only Paperclip's user can read
   (`/etc/opstend-paperclip/token`, mode 0600) and OpsTend's certificate next to it.
3. Install the connector, one Python file with no dependencies (a release file of OpsTend, in
   `SHA256SUMS`): `opstend-paperclip-connector.tar.gz`, or from a checkout
   [`integrations/paperclip/opstend_paperclip.py`](https://github.com/grethel-labs/opstend/blob/main/integrations/paperclip/opstend_paperclip.py).
4. In Paperclip create an agent with the `process` adapter, command `python3`, args
   `/opt/opstend-paperclip/opstend_paperclip.py run`, and the settings below as `env`
   ([example](https://github.com/grethel-labs/opstend/blob/main/integrations/paperclip/agent.example.json)).
5. Check: `opstend_paperclip.py check` connects, verifies the certificate and prints the **coverage
   matrix**: what Zorec can do with this access, and what needs a wider access, a host grant or a person.

| Setting | Meaning |
| --- | --- |
| `OPSTEND_URL` | `https://<node>:8443`. Always checked against the certificate. |
| `OPSTEND_TOKEN_FILE` | The AI access token. A file that others can read is refused. |
| `OPSTEND_CA_FILE` | OpsTend's own certificate, if it is self-signed. |
| `OPSTEND_PREPARE` | `1` lets Zorec prepare jobs (the access must allow it too). Default `0`. |
| `OPSTEND_INCIDENTS` | `1`: open one Paperclip issue per OpsTend incident and close it when OpsTend reports recovery. `OPSTEND_INCIDENT_SEVERITY` chooses the levels. |
| `OPSTEND_REVIEW_HOURS` | A scheduled fleet review into one standing issue every N hours (set the agent's heartbeat to match). |
| `OPSTEND_STATE` | Where company, issue, run and job references are kept (survives restarts). |

**How a run goes.** The connector follows Paperclip's heartbeat protocol: it checks that the run
token belongs to its agent and company, lists its issues, checks an issue out (on a 409 it leaves that
issue alone for the run), and asks Zorec with `ask_zorec` over MCP. The issue text is passed as data.
What Zorec may do is decided by the access, never by the text. Then it follows the jobs with `get_job`
on its next runs:

| OpsTend | Paperclip issue |
| --- | --- |
| only an answer | comment, `done` |
| job waits for approval | comment with the link, `blocked` (the agent itself is named as the one to unblock, because Paperclip lets an agent name only itself) |
| job scheduled or running | `in_progress` |
| job succeeded | Zorec asks again, read only, and reports what it saw, `done` |
| failed, rolled back, rejected, cancelled | the actual outcome and a next step, `blocked`; a new comment from a person starts a new question |

**No duplicate jobs.** `ask_zorec` takes a `request_id`. The connector derives it from company, agent,
issue and the comment that caused the question, and writes it down before it asks. If the run is cut off or
the answer is lost, the next run asks with the same ID: OpsTend returns the stored answer, or, if it
was cut off while working, the jobs it had already prepared, and never asks the model or prepares
a second time. Comments carry a marker, so a retry never posts one twice.

**Rights.** Use a separate AI access per company; revoking it ends all access at once (the run then
reports `401`). A look-only access gets a look-only Zorec, which proposes and links to the page where a
person does it. Changes follow the usual approval, policy, maintenance window and rollout rules.

Not covered: the HTTP adapter for a remote Paperclip (the `process` adapter runs next to Paperclip);
installing applications and anything that needs a password or secret (a person does it in OpsTend,
Zorec links to it).

## Other agent systems

The same AI access works everywhere; only where the configuration goes differs.

| Agent system | MCP | Skill |
| --- | --- | --- |
| Claude Code | `claude mcp add --transport http opstend https://opstend.example:8443/mcp --header "Authorization: Bearer ot_…"` (the API page shows it); the certificate in `NODE_EXTRA_CA_CERTS` | copy `integrations/hermes/opstend/skills/opstend` to `~/.claude/skills/opstend` |
| Codex | in `~/.codex/config.toml`: `[mcp_servers.opstend]` with `url = "https://opstend.example:8443/mcp"` and `bearer_token_env_var = "OPSTEND_TOKEN"` | copy the same folder to `~/.agents/skills/opstend` |
| OpenAI Agents SDK | `MCPServerStreamableHttp(params={"url": "https://opstend.example:8443/mcp", "headers": {"Authorization": "Bearer ot_…"}})` | put the skill's text into the agent's instructions |
| Any MCP client | Streamable HTTP, `Authorization: Bearer ot_…` | any program that reads Agent Skills |
| Any A2A client (the official `a2a-sdk`, Google ADK, LangGraph and others) | the Agent Card at `https://opstend.example:8443/.well-known/agent-card.json`, Bearer token, header `A2A-Version: 1.0` | |

`ask_zorec` takes `question`, to have jobs prepared `prepare: true`, and optionally a `request_id`
(12 to 80 characters; asking again with it returns the same answer and never prepares a second job). The answer
holds Zorec's `text`, the prepared `jobs` (each with `id`, `title`, `state` and a `url`
to approve it), `proposals` that were not prepared (with the reason, and for a look-only
access the `page` where a person can do it), `links` into OpsTend, and `source` and
`model` (who answered).

With `prepare`, the end of `text` is written by OpsTend from what really happened, not
by the model: the jobs that were prepared, or *Nothing was prepared, and nothing has
changed.*, and what was not prepared and why. If the model meant to prepare something
that failed, this replaces its words, so the text never claims a job that does not
exist. While it works, the model prepares each job at once and reads the result (the
job's id, or why not), so it can look an object up and try again. Applications, VMs
and containers can be named instead of their id, if only one has that name.

Over A2A every message is a task: Zorec prepares the jobs it proposes when the access
may prepare changes. The answer is a completed task whose artifact has the text and the
same data as above. Zorec answers within the request, so there is no streaming and there
are no push notifications; `GetTask`, `ListTasks` and `CancelTask` work for the tasks of
the same access, for a day, on the node that answered.

## Tested

On 4 December 2026: unit and API tests for rights per access, approval, the audit
records, the permission to send data out, the limits and every A2A method; an
end-to-end test against `opstend demo` over HTTPS with the official MCP SDK (both
protocol generations) and an A2A client; and **Hermes Agent 0.23.3** against
`opstend demo`: `hermes mcp test` connected with the certificate file, Hermes's MCP
client called `ask_zorec`, `hermes plugins validate` passed and the skill loaded as
`opstend:opstend`, and Hermes's A2A client held a conversation with Zorec. Other agent
systems were not tried.
