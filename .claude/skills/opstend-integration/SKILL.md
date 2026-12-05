---
name: opstend-integration
description: How to add or change a platform integration (Proxmox, Linux, a network source such as UniFi, SNMP, OPNsense, OpenWrt or MikroTik, or a new one) so it appears in inventory, network graph, actions and rollouts. Use when connecting OpsTend to another system or extending what an adapter can do.
---

# Adding an integration

1. **Model first.** Map the system to `core/models.py` types (Host, Guest, Device,
   Port, Network, Client, FirewallRule, Update). Add a field only if the UI or the
   automation will use it.
2. **Adapter.** Put it in `src/opstend/adapters/<name>.py`:
   - HTTP APIs use `httpx.AsyncClient` with `pinned_context(cert_pem)`; accept a
     `transport` argument so tests can pass `httpx.MockTransport`.
   - Command-line tools go through `Runner` (argument lists, allowlist). Add new
     programs to `ALLOWED` only if read-only or necessary, and add deny rules to
     `agent.DENIED_ARGS` for dangerous sub-commands.
   - Long operations: follow the native task until it finishes, then read back.
   - Implement the `Compute` protocol for anything with guests, so the UI offers the
     same actions. Raise `Unsupported` for what the platform cannot do and reflect it
     in `capabilities()`.
3. **Parsers are pure functions** with tests based on real output samples.
4. **Config.** Add a model in `config.py` (secrets as `*_file`), build it in
   `integrations.py` and merge its inventory in `collect()`.
5. **Network graph.** If the system knows links (LLDP, MAC tables, bridges, tunnels),
   feed them into `network/graph.build` so insights and the topology see them.
6. **Actions.** Add job actions in `actions.py` (both backends) and, for updates,
   a `TargetKind` and ordering in `cluster/rollout.py`.
7. **Demo data.** Extend `demo/fixtures.py` so the feature is visible without hardware.
8. **Tests.** Unit tests for parsers and adapter calls; API flow test; e2e if visible.

9. **Onboarding.** If people add this system in the web app, add it to the
   **Hosts → +** flow (`onboarding/`, `api/onboarding_api.py`) with a one-time login
   that creates a least-privilege account.

## Network sources

Anything that knows devices, ports, clients, networks or firewall rules is a **network
source**, never a special case. Keep the contract in `network/sources/__init__.py`:

- a module under `network/sources/<kind>.py` with a pure `parse()` and a class with
  `type`, `reads` and `actions`; read-only sources inherit `ReadOnly`. Declare an action
  only with a documented API and a test that reproduces it faithfully;
- errors as `SourceError(Problem…)`, a part the account may not read as a `gap`, never
  the device's own error text in an answer;
- an entry in `network/sources/registry.py` (fields, standard, how it was tested,
  `official=False` for an undocumented interface), the `RANK` for merging, a type in
  `config.NetworkSourceConfig`;
- tests against answers written by hand from the official documentation, in
  `tests/data/network/<kind>.json` with a `_note` saying so; emulate the device in CI
  where a maintained emulator exists (snmpsim for SNMP);
- once the kind ran against a real system (a lab VM is enough): its answers recorded
  under `tests/data/network/recorded/` (`_note` "RECORDED from …", addresses, MAC
  addresses and names replaced by documentation values, never lab addresses), with a
  test of what the system showed, and the hand-written answers corrected where they
  differ;
- a row in `docs/reference/interfaces.md#network-sources` and in
  `docs/network-sources.md`.

`network/modules.py` reads all sources and `merge.py` joins them; jobs `network.<action>`
go to a source of the device that declares the action.

Never claim an integration is verified on real hardware unless you ran it there; say
so in the PR and in `ROADMAP.md`.
