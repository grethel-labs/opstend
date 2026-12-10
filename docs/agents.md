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

## Other agent systems

The same AI access works everywhere; only where the configuration goes differs.

| Agent system | MCP | Skill |
| --- | --- | --- |
| Claude Code | `claude mcp add --transport http opstend https://opstend.example:8443/mcp --header "Authorization: Bearer ot_…"` (the API page shows it); the certificate in `NODE_EXTRA_CA_CERTS` | copy `integrations/hermes/opstend/skills/opstend` to `~/.claude/skills/opstend` |
| Codex | in `~/.codex/config.toml`: `[mcp_servers.opstend]` with `url = "https://opstend.example:8443/mcp"` and `bearer_token_env_var = "OPSTEND_TOKEN"` | copy the same folder to `~/.agents/skills/opstend` |
| OpenAI Agents SDK | `MCPServerStreamableHttp(params={"url": "https://opstend.example:8443/mcp", "headers": {"Authorization": "Bearer ot_…"}})` | put the skill's text into the agent's instructions |
| Any MCP client | Streamable HTTP, `Authorization: Bearer ot_…` | any program that reads Agent Skills |
| Any A2A client (the official `a2a-sdk`, Google ADK, LangGraph and others) | the Agent Card at `https://opstend.example:8443/.well-known/agent-card.json`, Bearer token, header `A2A-Version: 1.0` | |

`ask_zorec` takes `question` and, to have jobs prepared, `prepare: true`. The answer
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
