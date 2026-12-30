# Threat model

**English** · [Deutsch](de/bedrohungsmodell.md) · [Français](fr/modele-de-menace.md) · [Italiano](it/modello-delle-minacce.md) · [Español](es/modelo-de-amenazas.md)

What OpsTend protects, against whom, where the boundaries are, and what is left over.
It belongs with [Security](security.md), which describes each protection in detail.
Reviewed for 1.0 on 1 December 2026; every claim below is covered by a test named in
the last section.

## What is worth protecting

| Asset | Where it lives |
| --- | --- |
| Root on every machine | The agent on each machine (`opstend-agent`, root, Unix socket) |
| Data of applications | Volumes on the machines, backups (local and outside the fleet) |
| Secrets of applications and services (passwords, keys of AI providers) | In OpenBao: its volume and its backups |
| OpsTend's own access data: Proxmox accounts and network sources (UniFi, SNMP, OPNsense, OpenWrt, MikroTik), tokens, the way into OpenBao; the data key | Encrypted in the replicated store; the data key in `/etc/opstend/secrets` |
| Control of the fleet | Accounts and sessions, API tokens, AI accesses, the cluster's certificates |
| Integrity of OpsTend itself | Signed releases, the installation under `/opt/opstend` (root) |

## Who might attack

1. **Someone on the network** who can reach the web port or the cluster port.
2. **An application** that was taken over (a known flaw in its image).
3. **A person with an account** who wants more than their role allows.
4. **An AI program** with an AI access, or Zorec misled by what it reads.
5. **A machine at another site** (a rented server) that was taken over.
6. **The OpsTend service itself**, taken over through a flaw in OpsTend or one of its
   libraries: it runs as the unprivileged user `opstend`.
7. **A forged release** or a changed download.

## Boundaries and what stops each attacker

| Attacker | Stopped by | Tested by |
| --- | --- | --- |
| 1 Network | HTTPS, CSRF header, rate limits, every API route requires a role (except signing in, the setup code and the cluster join proof); cluster port only with a certificate from the cluster CA | `test_access_matrix.py`, `test_restricted_nodes.py`, `test_cluster.py`, `test_join_answer.py`, `test_join_tls.py` |
| 2 Application | Own user namespace, no capabilities beyond a few harmless ones, `no-new-privileges`, firewall towards host and LAN (`opstend isolate`); image scans; an application with an exploited flaw that the internet reaches is offered to be closed off. A copy tried in a sandbox (update, settings, restore test) reaches at most what the application may reach, never the LAN | `test_isolation.py`, `test_image_scans.py`, `test_rehearsal.py`, CI job *Public entry and sandboxes* |
| 2 Application, published | The same, and: only the public entry is open to the internet; it reaches one address and port per publication; a port for the public accepts only the entry while it is published; a refused configuration is never loaded; an entry with an exploited flaw behind it is offered to be withdrawn | `test_entry_config.py`, `test_entry_service.py`, `test_entry_api.py`, CI job *Public entry and sandboxes* |
| 3 Person | Role checked on every route against the account as it is *now*; changes of role or password end older sessions on every node; sensitive changes need the password again (or a fresh sign-in at the identity provider) | `test_access_matrix.py`, `test_users.py`, `test_oidc.py` |
| 4 AI | An AI access works only on `/mcp` and `/a2a`; at most the operator role whatever it claims (the one exception: Zorec for an administrator who asks it in the web app, `test_zorec_admin_rights.py`); the approving routes refuse a model's session; Zorec offers changes as buttons a person presses, and for another agent prepares jobs that wait for a person, with that access's rights, limited per access | `test_access_matrix.py::test_a_model_never_acts_as_an_administrator_and_never_decides`, `test_ai_tools.py`, `test_zorec_agents.py` |
| 5 Remote machine | Holds only a view; carries out, never commands; refused on all cluster routes that change anything; a copy of a volume leaves a machine only with a one-time ticket | `test_restricted_nodes.py` |
| 6 Service user | Root only through the agent, whose rules allow each program only in the forms OpsTend uses (below) | `test_agent_rules.py` (known escapes, OpsTend's own commands, 20 000 random variations) |
| 7 Release | Sigstore signature of `SHA256SUMS` bound to the release workflow; checksum of the wheel; every dependency installed at the version the release was tested with; dependencies checked for known vulnerabilities in every pull request; a CycloneDX SBOM with each release | `test_selfupdate.py`, CI job *Known vulnerabilities in dependencies* |

### The agent's rules

If the service user is taken over, it must not become root through the agent. Every
program on the agent's list has a rule in `src/opstend/agent_rules.py`; a program
without one is refused. The rules are allow-lists, not deny-lists:

- programs are named, never given by a path (only OpsTend's own command, which belongs
  to root);
- every option must be listed for the program; values of options are never paths or
  addresses unless the option exists for that (a restic repository);
- package managers install packages **by name from their configured sources** - no
  files, URLs, extra repositories, hooks or settings that run commands;
- `podman run` and `create` accept only named volumes, no host namespaces, no
  `--privileged`, capabilities only from a short list, no devices that are disks or
  memory, no files written or read on the host; podman's own options that name other
  programs or directories are refused everywhere; secrets come from standard input;
- `podman build` builds only the folder root fetched for that build, in the network
  of its sandbox, in a user namespace of its own, with fixed limits and capabilities;
  build arguments only name the outbound proxy, labels only the OCI source, revision and
  version, and the image's name starts with `localhost/opstend-built/`;
- `cat` reads seven named files and the attributes of network cards; `systemctl` takes
  unit names, never paths, and no verbs that write units or the environment; `ip` runs
  nothing in other namespaces; `restic` only backs up the data of guests and lists; it
  cannot restore, dump or use another password.

Found by this review on 1 December 2026 and fixed: the rules before checked only the name of the
program and a few words, and let all eleven of these through - a program from `/tmp`,
`/proc/self/root/etc/shadow`, `ip netns exec`, an apt hook, `systemctl link`, a container
with `/` mounted or `--privileged=true`, `podman --runtime`, a bind-mounted volume and
`restic dump`. Each is now refused by the live agent.

## What is left over (accepted, and how to reduce it)

- **Consoles.** An administrator can open a root console on a machine through the web
  app. The agent cannot tell a console an administrator opened from one the service
  user asks for, so on a machine with consoles, a taken-over service *is* root there.
  Where that matters, turn them off in `/etc/opstend/opstend.yaml` (root's file):
  `agent: {consoles: false}`. Then the rules above are the boundary.
- **What OpsTend itself may do.** A taken-over service can still do what OpsTend does:
  stop, start and remove applications, run any image (sealed as above), install updates
  from the configured sources, change its own firewall and VPN through its own
  validated commands. These are visible in the log of every machine's agent.
- **The leader.** Whoever controls the leading controller controls the fleet's
  decisions. Controllers should be machines you trust most; managed machines at other
  sites never lead.
- **Proxmox accounts and the accounts of network sources** are as powerful as the roles
  you give them; OpsTend creates a role with only what it needs when it adds a Proxmox
  host ([Operations](operations.md)), and [network sources](network-sources.md) lists
  the least each kind of source needs. Answers of network sources are data: OpsTend
  follows no redirects, takes no text of their errors into its own answers, and a source
  can change nothing it did not declare.
- **Software built from source.** Its build steps run what the project wrote, sealed in
  as above. The build reaches only the hosts a person approved, but what it downloads
  from them and what the repository contains end up in the image. Only build software
  whose repository you trust; the image is scanned like any other.
- **A kernel flaw** that breaks out of a container breaks the isolation of applications.
  Keep machines updated (OpsTend does this) and run software you do not trust at all in
  a VM.
- **The public entry.** It is open to the internet on purpose. Whoever takes it over
  reads and changes the traffic of the published names and holds their certificates'
  keys ([Security](security.md#the-public-entry)). It does not replace an application's
  own sign-in, and it does not slow down someone who asks very often.
- **Phishing of a person.** A second factor or sign-in through your identity provider
  helps; an AI cannot approve anything.

## How this stays true

- New API routes must declare a role or be added deliberately to the public list:
  `test_every_route_declares_who_may_call_it_or_is_public` fails otherwise.
- A new program on the agent's list needs a rule: `test_every_program_on_the_allowlist_has_a_rule`.
- New commands of OpsTend that the agent would refuse show up in the tests that run
  them and in the lab, where the agent's journal names every refused request.
- Dependencies are audited in every pull request (`pip-audit` against the locked,
  hashed runtime dependencies; `npm audit` for the web app).
