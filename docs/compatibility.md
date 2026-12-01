# What 1.0 promises

OpsTend counts its versions as [Semantic Versioning](https://semver.org) does:
**1.MINOR.PATCH**. A patch fixes; a minor release adds; only 2.0 may take something away.

## What stays as it is in every 1.x

- **The HTTP API** under `/api` ([reference](reference/api.md)): every operation of 1.0
  keeps its path and method, asks for no new required parameter or field, and still
  takes every field it took.
- **The MCP server** ([AI programs](mcp.md)): every tool keeps its name and its
  arguments in the same way.
- **The node configuration** `/etc/opstend/opstend.yaml`
  ([reference](reference/config.md)): a file that 1.0 read, every 1.x reads.
- **The file formats**: adapters ([format](reference/adapter.md)) and `opstend apply`
  ([format](reference/apply.md)) that are valid for 1.0 stay valid.
- **Your data**: the state of the cluster, backups and secrets written by a 1.x are read
  by every later 1.x. A backup can be restored by the same or a newer version.

This is checked, not only written down: `tests/contract/1.json` holds every operation,
MCP tool and key of 1.0, and the tests fail when a change takes one away or makes it
required (`scripts/contract.py`).

What does not count as an interface and may change in a minor release: how the pages
look and are arranged, the wording of messages, the order of fields in an answer,
pre-releases (the `preview` update channel), the demo, and the internals (Python modules, the protocol
between nodes, the layout of the files under `/var/lib/opstend`).

## Upgrades

- **From every 1.x to every later 1.x, directly and through the app**: no version has to
  be installed on the way. During a rollout nodes of the old and the new version work
  together; a node that does not come back healthy is put back to its old version.
- Before a minor release, the upgrade from each earlier minor release is tried on lab
  machines.
- **From 0.x**: versions that can update themselves from the app (0.26 and later) do so;
  older versions say in the app that they are too old and are updated once with the
  installer (`install.sh --version 1.0.0`); their data is kept.

## When something has to go

Something that 2.0 will remove is marked in 1.x at least six months before: in the
release notes, in this reference, and in the API's answers with the `Deprecation`
header ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) and, once the date is fixed,
`Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)).

## Security fixes

- The newest 1.x release gets every security fix; a fix comes as a patch release, which
  the app offers like any other update.
- After 2.0 is released, the last 1.x still gets security fixes for **twelve months**.
- Report a vulnerability privately as described in
  [SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## What 1.0 does not claim

Everything in 1.0 was tested on virtual machines in a lab. Where only real hardware can
tell, it is not yet claimed: changes on UniFi devices (shown as not possible, with the
reason), arm64 servers, and real Macs and phones beyond the browser tests. See
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
