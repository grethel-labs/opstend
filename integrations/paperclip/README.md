# OpsTend for Paperclip

Zorec, OpsTend's infrastructure agent, as an agent in a [Paperclip](https://github.com/paperclipai/paperclip)
company (tested with Paperclip 2026.1207.0). The full guide, with the settings, the status mapping and
what was tested: [Use Zorec from Hermes and other agents](../../docs/agents.md#paperclip).

| File | What it is |
| --- | --- |
| `opstend_paperclip.py` | The connector: one Python file, standard library only. Paperclip's `process` adapter runs it on every heartbeat (`run`); `check` tests the connection and prints the coverage matrix; `coverage --json` prints it as data. |
| `agent.example.json` | The agent to create in Paperclip (`POST /api/companies/{companyId}/agents`, or the UI). |

OpsTend's web app shows the steps with your address and a new AI access: **Settings -> API -> Agent
systems -> Connect Paperclip**.
