# Design: the inner architecture of the code

Status: the owner approved **stages 0 and 1** on 2026-12-29. Stages 2 to 6 are the plan,
each waits for a decision of its own. What is built is said in section 6. The numbers in
section 1 were measured on that day.

This page is about how the code is built inside. What OpsTend is made of as a product (core,
system services, applications) is the [target architecture](target-architecture.md); how it
works today is [architecture](architecture.md).

**In short:** OpsTend is not written anew, it is rebuilt while it runs. The core stays.
Everything that comes from outside (runtimes, operating systems, other systems, OpsTend's own
services) is connected through four fixed contracts, and every adapter of a contract has to
pass the same tests. The runtimes come first.

## 1. What is in the way today

| Measured | What it means |
| --- | --- |
| 2 files are part of every third change | `runtime.py` and `actions.py` were touched by 158 of 460 changes since 15 December. Mistakes there reach far. |
| One class with 208 methods | `Runtime` (4,162 lines) starts, knows and wires everything by hand. |
| 112 places in 43 files ask for the runtime | "Is this Podman, a Proxmox container or a VM?" is decided all over the code. Some of it is right, for example when an application moves. The rest is why functions are missing or forgotten for single runtimes. |
| 6 shared tests for all runtimes | They check names and the choice, not what a runtime does. |
| 36 files with special cases per Linux family | Debian, Red Hat, SUSE, Alpine and Arch are mixed, mostly in one file of 1,800 lines. |
| 113 pairs of packages depend on each other | 822 imports are hidden in functions because of it. |

What is good already and becomes the model: the contract of the
[network sources](architecture.md#network-sources). Each source says what it can read and
change, and names its gaps.

## 2. The layers

| Layer | What it is | May import |
| --- | --- | --- |
| Assembly | the process and its wiring: `runtime`, `actions`, `agent`, the command line, the demo | everything |
| Access | web app and API, AI programs (MCP), the client | domain modules, core, contracts, base |
| Domain modules | applications, backups, updates, public entry, network, security, memory guard, Zorec and the others. In the end each brings its jobs, routes, background work, settings and tests along | core, contracts, base |
| Core | state, jobs and approvals, policy, audit log, the cluster, secrets, the shared models | contracts, base |
| Contracts | runtime, operating system, external system, own service | base, and the shared models |
| Adapters | Podman, Proxmox containers, VMs; Linux families; Proxmox, UniFi, FreeIPA, OpenBao; and so on | contracts, core, base |
| Base | small helpers without knowledge of OpsTend: texts, configuration, TLS | nothing above it |

`scripts/architecture.py` says which module belongs to which layer. What is not named there
is a domain module. The root side of Podman (`plan`, `hostprep`, `isolation`, `ingress`,
`transfer` and others in `workloads/`) counts as an adapter already, although it still lies
beside the domain modules.

### Three rules

1. **Imports go down only.** Imports for type checking do not count.
2. **Nothing outside the adapters asks for a name.** It asks "can you publish UDP?", not
   "are you Podman?".
3. **What an adapter cannot do, it says,** with the reason. The web app, the API and the
   preview show exactly that.

### How they are kept

`tests/test_architecture.py` compares the code with three lists in `tests/architecture/`:

| List | An entry |
| --- | --- |
| `imports.txt` | one import against the direction: `module -> module` |
| `two-way.txt` | two packages that import each other: `package <-> package` |
| `runtime-names.txt` | a function that names a runtime, how many lines do, and why: `stage 1` (what its backend will be asked instead) or `stays` (a reason that holds after stage 1 too) |

The lists hold what was there when the rules came, and only get shorter. Something new fails
the test: solve it without the import or the name. An entry that is no longer in the code
fails it too; strike it with

```sh
python3 scripts/architecture.py --prune
```

The script never adds an entry. After a file or function is renamed, write its new name into
the list by hand, in place of the old one.

## 3. The four contracts

| Contract | What it covers | Who keeps it |
| --- | --- | --- |
| Runtime | start and stop, network and isolation, ports (TCP and UDP), data and backup, secrets, console and one-off commands, images and updates with a way back, trial, preparing the host, setting up a guest | Podman, Proxmox container, Proxmox VM, libvirt VM |
| Operating system | packages and security updates, services (systemd, OpenRC), firewall, restart and kernel, preparing for containers | one adapter each for Debian/Ubuntu, Red Hat, SUSE, Alpine and Arch; Proxmox VE is Debian with a profile of its own |
| External system | connect with a pinned certificate, check, read (gaps are named), change by a job only, undo, the same errors, tested versions | Proxmox, UniFi and the other network sources, FreeIPA, OpenBao, storage locations, notifications, AI providers |
| Own service | address and key, health, version of the contract, backup and restore | advisories, inference, identity, directory and the other services of grethel-labs |

**One series of tests for each contract.** The same tests run against every adapter. A runtime
that CI cannot offer (Proxmox VE) is tested in a lab before a change to it is released; stand-ins
take its place in CI and prove less.

**The other repositories stay on their own.** OpsTend publishes the contracts with their tests
with every release, and the services check themselves against them in their own CI.

## 4. Languages

The core stays Python. The agent, which runs as root on every host, may later become a single
program in Rust. Before that it needs a fixed protocol: named requests with fixed fields
instead of checked command lines, which makes it safer in Python already. That change comes
last and is decided by measurements after a first piece.

## 5. Stages

| Stage | Contents | Done when |
| --- | --- | --- |
| 0 Guard rails | the rules above as a test, the lists, the frame of the contract tests; nothing behaves differently | something new that breaks a rule fails CI |
| 1 Runtimes | complete the contract, backends say what they can do, special cases move into the adapters. Closes gaps on the way: UDP for Proxmox containers and libvirt (#1073), a shorter pause for backups (#998), a trial with a way out (#1090), setting up a Proxmox VM through its server (#1083) | outside the adapters only entries marked `stays` name a runtime; all four runtimes pass the series or name their gaps |
| 2 Domain modules | split the two large files, one module per pull request; the memory guard is the model | `runtime.py` and `actions.py` only put together; a new function needs one line there at most |
| 3 Operating systems | one adapter per Linux family, tested with recorded real output | no name of a package manager outside the adapters |
| 4 External systems | the contract of the network sources for the others: Proxmox first, then FreeIPA, OpenBao and storage locations | all report errors, gaps and abilities the same way |
| 5 Own services | publish the contracts, check the repositories against them | every connected service checks itself in its CI |
| 6 Agent | the fixed protocol, then a first piece in Rust, then a decision | memory, size and behaviour are measured on every Linux family |

What holds in every stage:

- No function goes away. API, adapter format, approvals and stored data stay as they are, and
  nodes of different versions work together during an update.
- Moving code and changing it never happen in the same pull request.
- Each step is tried live: updating from the version before, mixed versions, restore, and a
  change of leader. What only tests show is said so.
- Security problems and lost data come first.

## 6. What is built

- The rules with their test and lists (stage 0).
- The contract tests (stage 0), `tests/runtime_contract/`: one series of cases for all four
  runtimes. Each says what the contract promises: units run, stop, start and come back with
  their data; the data goes only when it is meant to; a secret reaches the program and no plan;
  ports, checks, logs and digests answer. The same cases run
    - against stand-ins in every test run (for Proxmox VE and libvirt with the real root command
      behind them, so only the programs it calls are made up), and
    - against the real thing: Podman in CI for every change to code, a virtual machine with
      libvirt and Podman on Fedora with SELinux every night and when their files change, Proxmox VE by hand on a throwaway machine
      (`scripts/lab/runtime-contract.sh`).

  What a runtime cannot do yet stands in `GAPS` in `test_runtime_contract.py` with the reason;
  what it does wrong in `WRONG` with its issue. Either fails once it is no longer so, until its
  entry is gone. Not shown by either: a new virtual machine
  joining the fleet.
- Not yet: all of stages 1 to 6.
