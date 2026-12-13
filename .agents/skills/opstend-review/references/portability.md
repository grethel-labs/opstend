# Can the next provider join without a change to OpsTend?

Apply this question across the fleet. Record the shared contract, implementation owner,
consumer and evidence for each component. Use the interface appropriate to the layer.

| Scope | What to compare |
| --- | --- |
| Controllers, agents, policy and jobs | Which responsibilities must work with all optional services down? Can the core start, authorize repairs, enforce isolation and recover without a circular dependency? |
| Compute, hosts and network sources | Compare the Compute and NetworkSource contracts, capabilities, inventory, topology and failure reporting. A read-only source should expose its limits consistently. |
| System services | For every slot compare built-in, managed, external, absent and planned providers as applicable. Include services without their own repository and providers outside the catalog. |
| Applications | Compare catalog, hand-written, third-party and Zorec-generated adapters. Check single-container and multi-container apps with persistent data. |
| Consumers | Follow the same operation through UI, API, CLI, declarations, Zorec and automation wherever offered. Check terms, availability, roles, previews, approval, readback and errors against the same underlying job. |

Reconcile these rows with imports, runtime registries, build and release workflows,
service manifests, active workloads and documented architecture. Include undeclared
dependencies and discrepancies between desired and observed state. For a large fleet
list every component and say which combinations were actually exercised.

## Draw the boundary

- For each managed service trace source repository and revision → build or pinned
  container digest → exported adapter → catalog or import → installed provider →
  consumer. Identify the authoritative adapter. Check whether OpsTend can add the
  service by importing that adapter and its release artifacts. Flag divergent copies,
  built-in twins, parallel installers and any VM or host requirement needing justification.
  Separately assess connections to services the operator already runs elsewhere.
- Compare `provides`, `uses`, settings, secrets, health, updates, backup and restore.
  Trace actual calls in OpsTend, the UI and automation. Identify product-specific
  branches, private routes and custom settings pages. Distinguish ordinary catalog
  data from code that must change to support a different provider.
- Classify each exception as essential core, reusable adapter capability or provider
  logic. Justify core against docs/target-architecture.md. Keep provider behavior in
  the provider repository or its adapter. For a missing public capability, show how
  two independent providers could use it and how to migrate without losing features.

## Prove that external software stays easy to install

Test three independent paths. For each, follow the operator from first input to a
working feature. Count manual settings, repeated inputs, CLI detours and unexplained
decisions. Capture the first failing step and the smallest change that would remove it.

1. **Ordinary upstream project.** Start with a supported repository that ships
   no OpsTend metadata. Exercise Zorec's adapter workflow from the URL or install instructions. The upstream author should need
   no code changes, special panel, Grethel Labs account or catalog listing. Trace
   the chosen commit, published image or source build, generated adapter and any
   correction after a failed trial. Test fixed-rule drafting without a model separately.
2. **Project with an adapter.** Load an independent project's unmodified manifest
   through the public contract. Check an optional settings panel and slot integration
   without private API access, name checks or frontend patches. A fixture can test
   the contract when no external provider is available. Label that limitation.
3. **Already running elsewhere.** Connect an external provider through documented
   settings where supported. Verify health reporting, trust and ownership of updates
   and backups. An external connection does not prove installation from source.

For the first two paths check draft validation, sealed trial with disposable secrets,
cleanup after failure, admin approval, install preview and execution, readiness and a
real consumer operation. Record each step separately. A draft, an Install link or a
passing demo leaves the deployed outcome unverified. Keep real changes confined to
an explicitly authorized lab. Check that untrusted input or a failed trial cannot
skip approval or expand permissions. See docs/adapters.md and src/opstend/builder/.

## Test change over time

For each critical dependency trace setup, operation, upgrade and removal. Exercise
representative transitions in isolation or inspect existing evidence. Check provider
replacement, address and key rotation, version skew, interrupted jobs, loss of a host
or site, rollback and recovery. Confirm consumers reconnect, old access is withdrawn,
data survives as promised and a retry creates no duplicate resources. Verify that
optional dependencies can fail visibly without disabling unrelated management.

Rank improvements by the number and importance of affected consumers, the impact
of failure and cost to operators. Prefer a shared fix when multiple services hit the
same limit. Give one acceptance test for the existing provider and one for a new
external provider, including a failure case.
