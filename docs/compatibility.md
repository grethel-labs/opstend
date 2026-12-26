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

## Upgrades that were tested

On 5 December 2026, on lab machines: the newest patch release of every minor version
from 0.2 to 0.46, and 0.47.0 (46 versions), each installed with its own installer and
set up, then updated to 0.47.1. All 46 came up healthy with their data. 0.47.1 then
updated through the app to 0.47.3, and a lab of five nodes from 0.47.3 to 0.47.4, the
code of 1.0, one node after the other.

- 0.22 and newer update through the app; 24 of them did so here.
- 0.32 and 0.33 ask only GitHub's API for a new release; newer versions fall back to the
  release pages when the API's limit of 60 requests an hour per address is used up. In
  the lab about ten machines share one address and had used it up, so these two took
  the installer, as the app says, to 0.47.1 and to 0.47.3, and came up healthy with
  their data. On 2 December 2026, with the limit free, they updated through the app.
- 0.2 to 0.21 cannot update from the app, say so there, and were updated once with the
  installer (`install.sh --version …`).

During a rollout, nodes of the old and the new version work together; a node that does
not come back healthy is put back to its old version.

## When an operation is deprecated

An operation that is to be removed is marked in the API's answers with the `Deprecation`
header ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), with `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) once a date is set, and with
`deprecated` in the OpenAPI description. Deprecated in 1.0, and still working:

| Deprecated | Since | Instead | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4 December 2026 | `GET /api/network/sources` (the same sources; the old list keeps its earlier ids and capability names) | none set |
| configuration key `integrations.unifi` | 4 December 2026 | `integrations.network` with `type: unifi`; the old key is still read and taken over, with a warning in the log | none set |
| action names `unifi.*` (for example `unifi.device_restart`) | 4 December 2026 | `network.*`; the old names run the new actions | none set |
| `PUT /api/vulnerability-data` and the field `fallback` of `PUT /api/vulnerability-data/external` | 6 December 2026 | nothing: OpsTend no longer asks osv.dev, KEV and EPSS itself, so there is nothing to fall back to. Both are accepted and change nothing; `fallback` in answers is always `false` | none set |

See [network sources](network-sources.md#earlier-names) and
[vulnerability data](vulnerability-data.md).

## A change made for safety

`DELETE /api/offsite` (stop copying backups to the first backup target) needs
`your_password`, the password of the administrator who calls it, in its body. Since
storage locations, it removes that whole location with its secrets, and every such change
needs a confirmed identity, as `DELETE /api/storage/locations/{id}` does. A call without
the field is answered with 422, one with a wrong password with 403. The contract test
does not report this, because the field has a default in the API description.

## Settings are changed by a job

Until 23 December 2026 the calls that change settings saved at once. They now prepare a job:
the answer is `202`, in the same form as before with the values that still hold, plus `job`
and its address in `Location`; the change holds once a person approved the job. `200` means
that nothing waits: everything was so already. Switching the kill switch on in the web app
still holds at once. This concerns `PUT` on `/api/policy`, `/api/zorec/settings`,
`/api/notifications`, `/api/apps/update-default`, `/api/catalog/look`,
`/api/relocation/settings`, `/api/public-entry/external`, `/api/network/modules/router`
(its answer is a list, so only `Location` names the job), `/api/hosts/{id}/update-mode` and
`/api/workloads/{id}/update-policy`, `/backup-policy` and `/recovery-policy`, and
`POST /api/policy/preset`. A script that relied on the change being in place has to wait for
its job. It also concerns `PUT` on `/api/catalog/sources`, `/api/catalog/{id}/build-hosts`,
`/api/cluster/nodes/{id}/controller`, `/api/directory/external`, `/api/storage/rules` and
`/api/vulnerability-data/external` (here `DELETE`, too). The jobs for the
controller, the Directory and the storage rules are approved only by an administrator signed
in to the web app. `POST /api/settings/changes` changes any of them by name; for the
Directory only to an external one.

Zorec and programs with an API token prepare the storage rules, an external Directory and a
new address of an own vulnerability data service too. The approval then asks for the proof
that only a person has: their own password, the CA fingerprint they compared, or the key of
the service (`password`, `compared`, `key` of `POST /api/jobs/{id}/approve`). Until every
machine has this version, such a job is not prepared.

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

On Debian 12, two things do not work yet: with its Podman 4.3, applications with an allow list
for outbound connections cannot be installed, because their outbound proxy does not start
([#924](https://github.com/grethel-labs/opstend/issues/924)); with its restic 0.14, no storage location can be added, so there is no backup
outside the fleet ([#925](https://github.com/grethel-labs/opstend/issues/925)). The secrets store (OpenBao) installs.
