# Glossary

[Deutsch](de/begriffe.md)

## Machines and the cluster

| Word | Meaning |
| --- | --- |
| **Node** | A machine that runs OpsTend and belongs to the cluster |
| **Host** | A managed system: a node, a Proxmox node or another machine |
| **VMs and containers** | What runs on a host: virtual machines, LXC and containers (Proxmox calls them guests). Not the same as a service, which is the software inside. |
| **Cluster** | All nodes together; they share data and work |
| **Controller (voter)** | A node with a vote: voters hold the data, decide together and elect a **leader**. A majority must be reachable |
| **Member** | Your own machine at home without a vote |
| **External / managed** | A node at another site without a vote. It only carries out and reports about itself ([security](security.md)) |
| **Connection code** | A code that works once, for 30 minutes, with which a node joins |

## Changes

| Word | Meaning |
| --- | --- |
| **Job** | Every change: preview → approval → execution → check → rollback on failure |
| **Approval** | You or your policy allow exactly this preview. If the system changed since, it is refused |
| **Policy** | What OpsTend may do on its own, with budgets, a maintenance window and a kill switch |
| **Zorec** | The assistant. It explains, shows and prepares jobs; it works without AI too |

## Services

| Word | Meaning |
| --- | --- |
| **Application** | Installed software with one or more containers |
| **Adapter** | The description of how OpsTend runs a piece of software ([format](reference/adapter.md)) |
| **Adapter update** | An installed application built again from a newer version of its adapter; settings, secrets and data stay ([app updates](app-updates.md#adapter-updates)) |
| **Draft → tested → approved** | The states of your own adapters. "Tested" means the checks passed in a sandbox. Only "approved" runs in operation |
| **Sandbox** | A sealed copy that removes itself. Trying an adapter: no internet, no real data. Trying an update or a backup: a copy of the data, and the internet only as far as the application may reach it |
| **Catalog** | Built-in and approved adapters |
| **System service** | An application (or built-in part) the system itself needs, such as notifications. Violet in the app |
| **Independent application** | Everything else. Blue in the app |
| **Slot** | A capability the system needs (VPN, secrets, sign-in …) that can be built in, run by OpsTend or external |

## Protection and failures

| Word | Meaning |
| --- | --- |
| **Restore test** | OpsTend restores the newest backup in a sandbox to prove it works |
| **Isolation** | Every application has its own network and user namespace; what it may reach is stated explicitly |
| **Fencing** | A returning host stops its old copy of an application that now runs elsewhere, and keeps its data |
