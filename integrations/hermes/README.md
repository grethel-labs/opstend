# OpsTend for Hermes Agent

Zorec, OpsTend's infrastructure agent, inside [Hermes Agent](https://hermes-agent.nousresearch.com/)
(tested with Hermes 0.23.3). The full guide: [Use Zorec from Hermes and other
agents](../../docs/agents.md).

| File | What it is |
| --- | --- |
| `opstend/` | A portable plugin ([Agent Plugins 1.0](https://agent-plugins.org/specification)) with the skill `opstend` ([Agent Skills](https://agentskills.io/specification)): when to ask Zorec, how to hand it tasks, and that a person approves every change. |
| `config.yaml` | The connection: OpsTend's MCP server and Zorec as an A2A agent, for `~/.hermes/config.yaml`. |

The connection is not part of the plugin: Agent Plugins 1.0 forbids credentials in a
plugin, and its addresses cannot hold variables, while every OpsTend has its own address
and certificate. OpsTend's web app shows the lines to paste, with a new AI access
(**Settings → API → Agent systems**).

Install the plugin from a release (it is in every release from the version that added it):

```sh
mkdir -p ~/.hermes/plugins
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/opstend-hermes-plugin.tar.gz \
  | tar -xz -C ~/.hermes/plugins
hermes plugins enable opstend
```

or from a checkout of this repository: `cp -r integrations/hermes/opstend ~/.hermes/plugins/`.
