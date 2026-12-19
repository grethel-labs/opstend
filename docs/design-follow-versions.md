# Design: approved services follow their new releases

Status: draft, waiting for the owner's approval.

## Why

The owner, 2026-12-13: "Die Versionen sollen sich bei einmal freigegebenen Services mit
erhöhen automatisch." Once a service is trusted, a new release of it should reach the
catalog, and then the applications, without a person approving every version again.

Today two things stop that:

1. **Built-in services need an OpsTend pull request for each release.** quality-guard,
   advisories and inference ship as vendored copies in `src/opstend/catalog/`. A new
   release reaches the fleet only after someone copies the new adapter into OpsTend and
   OpsTend releases.
2. **Found services cannot move on.** Catalog discovery (#296) finds a service's newest
   release, but `take` refuses to touch an approved entry ("needs a new id"). Each new
   version would be a new draft under a new id, with a new sandbox and a new approval.

Applications already get a newer adapter through the adapter update
(`workloads/redefine.py`): an offer, a trial on a copy of the data, the switch, and a
rollback on failure. What is missing is only that the **catalog entry** follows.

Three gaps in the service releases also show up:

- quality-guard 0.1.0 is marked as a pre-release, because the shared release action marks
  every 0.x release that way. Discovery skips pre-releases, so it never sees quality-guard.
  quality-guard also lacks the topic `opstend-service`.
- advisories publishes no adapter file with its release. Discovery then reads
  `integration/opstend/adapter.yaml` at the release tag, and at `v1.1.0` that file still
  names the 1.0.0 image. The commit that points it at 1.1.0 came after the tag.
- An image is followed only when its build record can be verified, so the release must
  carry a GitHub build-provenance attestation of the image digest.

## Goals

- **Follow.** A catalog entry that is approved (taken from a source and approved by a
  person) or built in (shipped with OpsTend from a project's own repository) takes a
  strictly newer release of the same adapter id from the same repository by itself.
- **Automatic only when safe.** It follows by itself when all three hold:
  - every image is pinned and its signed build record is verified as built by that
    repository;
  - the file passes the rules for every adapter;
  - the new version may reach or do nothing that the version in use may not.

  Otherwise the new version waits for one click by an administrator, and the version in
  use stays.
- **Applications** get the new version only through the existing adapter update, as their
  update policy says. A change that reaches further still asks a person.
- **A person can switch following off** for each source. It is on by default.
- **Built-in entries win again.** When an OpsTend release ships a version of a built-in
  adapter that is at least as new as the followed one, the built-in one is used and the
  stored one is removed.
- **The service repositories publish followable releases** (the release contract below).
  advisories and quality-guard are brought up to it.

## Non-goals

- Following branch heads, pre-release versions (`1.2.0-rc.1`), or going down to an older
  version.
- A second update path for applications, or changes to how applications update.
- Following adapters that a model drafted, or that a person wrote by hand without a source.
- Private repositories, and registries other than the ones discovery already reads.

## Anti-goals

- An approval that grows by itself. A version that gets wider rights is never taken
  without a person: more network, new ports reachable from outside the application, a
  device, a capability, containers of its own, a writable image, filling or using a slot
  of the fleet.
- Trusting an unsigned image, or one signed by another repository, because the version
  number fits.
- A followed version silently shadowing a newer built-in one after an OpsTend update.

## Constraints

- **The checks stay in place.** Found files stay untrusted data and are read with
  `draft.check(by_person=True, published=True)`, so builds from source are refused. Images
  are pinned by digest. Signatures are checked with the Sigstore bundle verification that
  is already in `builder/published.py`.
- **Who decides.** Only the leader writes, through `rt.write` (replicated). An operator may
  take found services as drafts, but **only an administrator** approves a waiting version.
- **Audit.** Every change is recorded:
  - `adapter.follow` (actor `opstend`): from and to version, release, file SHA-256, image
    digests, signatures;
  - `adapter.follow.approve` (actor: the administrator);
  - `adapter.superseded` (actor `opstend`).
- **The shared release action of grethel-labs stays as it is.** It marks 0.x releases as
  pre-releases. Discovery judges a version by its **version string** instead: a SemVer
  pre-release suffix (`-rc.1`) is skipped, and a plain `0.y.z` counts.
- **Texts** in English, German, French, Spanish and Italian. New locale keys are inserted
  mid-file, not at the end.

## Approaches considered

1. **A release bot opens OpsTend pull requests for each service release** (vendoring
   automated). It was rejected for three reasons: every release still means an OpsTend
   release; fleets on older OpsTend versions never get the new service version; and it
   does not help services found through discovery.
2. **Treat every newer found version as a draft again.** This is what happens today. It is
   safe, but it is exactly what the owner does not want.
3. **Follow in the catalog, gated by signature and "no wider rights"; applications through
   the existing adapter update.** Chosen. It reuses discovery, the signature check and the
   rights rules of `redefine.describe`, and it adds no new update path.

## The design

### A. OpsTend (repository `opstend`)

- **`builder/follow.py`** (new): `newer`, `repository_of`, `entry_of`, `judge`,
  `follow_all`, `approve` and `superseded`. It runs after each look (`look_and_keep`),
  which happens daily and on "look now". For each found item it sets `Found.follow`.
- **What an item is a version of.** An item is a version of an entry when both have the
  same adapter id and:
  - for a stored approved entry, its `origin` equals `item.repository`;
  - for a built-in entry, its `homepage` names that GitHub repository.
- **Rules the version in use breaks already.** A found item that is a version of an
  entry, with every image's signature verified, is not stopped by a problem of the rules
  for found adapters that the version in use has in the same words (the same service,
  port and reach; for example inference's gateway publishes a port to the internet).
  `widens(old, new)` decides then; anything new or wider stays a problem or waits for an
  administrator. New services keep every rule. (Coordinator's decision, 2026-12-19.)
- **Rights.** `workloads/redefine.py` gets `widens(old, new) -> list[str]`, the
  adapter-to-adapter form of the "grows" rules, with the same words. `describe` keeps its
  behaviour.
- **Built-in against followed.** `Runtime.adapters()` uses a stored adapter with a
  built-in's id only while it is approved and strictly newer than the built-in one.
  `superseded` removes stored copies that a built-in one has caught up with.
- **Discovery.** It reads the newest release whose version string has no pre-release
  suffix, whatever GitHub's pre-release flag says (see Constraints).
- **Sources.** `CatalogSource.follow: bool = true`, shown and switchable in the web app
  under Catalog, Sources.
- **Web app.** It shows the state of each found service:
  - "Followed: 1.1.1 replaces 1.1.0 (signed, no new rights)";
  - "1.2.0 waits for an administrator", with the reasons, and the button "Approve 1.2.0"
    for administrators;
  - "Current".
- **Docs:** `docs/adapters.md` (how to publish so that OpsTend follows), the security
  pages in all five languages, and the API reference (generated).
- **Work already done:** a stopped subagent left a large part of this. It is saved as
  `/srv/claude-work/tmp/follow/salvage-follow.patch` and `salvage-new/`, on a base from
  2026-12-13. It must be brought onto the current main and finished.

### B. Service releases (repositories `advisories` and `quality-guard`)

- **advisories:** the release workflow writes `opstend-adapter.yaml` with the image just
  built, named by tag and digest, uploads it as a release asset, and checks that the asset
  names exactly the attested digest. The first release with it is a fix release (1.1.1),
  which is also the real follow case for A's live test: OpsTend ships advisories 1.1.0
  built in.
- **quality-guard:** add the repository topic `opstend-service`. It already publishes the
  asset and the attestation.
- **inference:** already meets the contract (assets, attestations, topic). No change.

## Interfaces (contract)

**Release contract: what a service release must carry for OpsTend to follow it**

| Item | Rule |
| --- | --- |
| Repository | public, with the topic `opstend-service` |
| Release | not a draft; tag `v<version>`; `<version>` is SemVer without a pre-release suffix |
| Adapter | one or more assets `opstend-<name>.yaml` (pattern `opstend-[A-Za-z0-9_.-]{1,80}\.ya?ml`); `version` in the file equals the release version |
| Images | every `services[].image` is `<registry>/<repo>:<version>@sha256:<64 hex>` |
| Signature | for each digest, a GitHub build-provenance attestation (`actions/attest-build-provenance`) made by a workflow of the same repository (issuer `https://token.actions.githubusercontent.com`) |
| Rights | a release that widens rights is allowed, but it waits for an administrator |

**OpsTend API**

| Endpoint | Change |
| --- | --- |
| `GET /api/catalog/sources`, `PUT /api/catalog/sources` | each source has `follow: bool` (default `true`) |
| `GET /api/catalog/published` | each found item has `follow: null \| {state: "followed"\|"waits"\|"current", adapter: str, current: str, automatic: bool, reasons: [{text}]}` |
| `POST /api/catalog/published/approve` | body `{key}`, administrators only; answers `{saved: <id>}`. Errors: `404` (no such item), `409` (it is not waiting, or its source no longer offers it), `403` (not an administrator) |
| `POST /api/catalog/published/take` | unchanged for new services; for an item whose `follow.state` is `followed` or `current` it answers `409`; for one that `waits` it keeps the way of #371 (the newer version waits beside the approved one as `adapter_pending`, to be tried in a sandbox), while `approve` replaces the version in use directly (coordinator's decision, 2026-12-19) |

**Audit actions:** `adapter.follow`, `adapter.follow.approve`, `adapter.superseded`, `adapter.source` (actor `opstend`: an approved entry taken before OpsTend noted its repository is recognised as the repository's own adapter, with repository, release and SHA-256; added 2026-12-19 by the coordinator).

**Order:** B (advisories 1.1.1 released with its asset) before A's final live test. A
builds and runs its tests against the contract without waiting for B.

## Decided by the owner

- 2026-12-13: approved services follow new releases automatically.

## My calls (correct me)

- Automatic only when the image is signed by the same repository **and** the new version
  gets no wider rights. Otherwise it waits for one click by an administrator.
- Following is on by default and can be switched off for each source.
- Built-in services follow too, and a newer built-in version wins again.
- Pre-releases are recognised by the version string, not by GitHub's flag, so 0.x
  services can be followed.
- advisories gets its adapter as a release asset in a fix release, 1.1.1.

## Left to the builder

- The UI layout of the follow states, within the existing Catalog page.
- Whether `superseded` runs at start-up or after each look; both are fine.
- The exact wording of the reasons, within the words `redefine` already uses.
