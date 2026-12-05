# Compatibility

OpsTend numbers its versions as [Semantic Versioning](https://semver.org) describes:
**MAJOR.MINOR.PATCH** - a patch fixes, a minor version adds, a major version may remove
something.

## What the tests check

The interfaces of 1.0 are recorded in `tests/contract/1.json`: every operation of the
HTTP API under `/api` ([reference](reference/api.md)), every tool of the MCP server
([AI programs](mcp.md)), every key of the node configuration
([reference](reference/config.md)) and of the adapter and `opstend apply` formats
([adapters](reference/adapter.md), [apply](reference/apply.md)). The tests fail when a
change removes one of them, makes a new parameter or field required, or stops taking a
field (`scripts/contract.py`, `tests/test_contract.py`).

Not covered by this check: how the pages look and are arranged, the wording of messages,
the order of fields in an answer, pre-releases (the `preview` update channel), the demo,
and the internals (Python modules, the protocol between nodes, the files under
`/var/lib/opstend`).

## Added since 1.0

Additions keep what 1.0 offered; a client that does not know them works as before.

| Where | What |
| --- | --- |
| `POST /api/workloads/{workload_id}/actions` | `adapter` with the action `update`: install the [adapter update](app-updates.md#adapter-updates) offered for that version |
| `GET /api/workloads/{workload_id}/updates`, `GET /api/app-updates` | `adapter`: the adapter update offered (`current`, `version`, `images`, `changes`, `asks`, `fixes_only`, `blocked`, `failed`), or `null` |
| `POST /api/workloads/{workload_id}/settings` | 409 for a setting that only a newer version of the application's adapter has |

## Upgrades that were tested

On 2 December 2026, on lab machines: the newest patch release of every minor version
from 0.2 to 0.34 (33 versions), each installed with its own installer and set up, then
updated to 0.35.2, the code of 1.0. All 33 came up healthy with their data. 0.22 and
later updated through the app; 0.2 to 0.21 cannot update from the app, say so there, and
were updated once with the installer (`install.sh --version …`).

During a rollout, nodes of the old and the new version work together; a node that does
not come back healthy is put back to its old version.

## When an operation is deprecated

An operation that is to be removed is marked in the API's answers with the `Deprecation`
header ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), with `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) once a date is set, and with
`deprecated` in the OpenAPI description. None was deprecated in 1.0. Since then:

| Deprecated | Since | Instead | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4 December 2026 | `GET /api/network/sources` (the same sources; the old list keeps its earlier ids and capability names) | none set |
| configuration key `integrations.unifi` | 4 December 2026 | `integrations.network` with `type: unifi`; the old key is still read and taken over, with a warning in the log | none set |
| action names `unifi.*` (for example `unifi.device_restart`) | 4 December 2026 | `network.*`; the old names run the new actions | none set |

See [network sources](network-sources.md#earlier-names).

## Security

Report a vulnerability privately as described in
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## What was not tested

Everything above was tested on virtual machines in a lab. So were the network sources
OPNsense 26.7, OpenWrt 25.12.6, RouterOS 7.24.7 (over REST and over SNMP) and Net-SNMP
5.9 on Debian 13, but not on hardware switches, firewalls or access points; UniFi only
against recorded answers ([network sources](network-sources.md#kinds-of-source)).
arm64 servers, and real Macs and phones beyond the browser tests, were not tested. See the
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
