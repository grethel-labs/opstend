# Adding any software

!!! tip "Illustrated, step by step"
    [Add your own service](guide/en/services.md) ([deutsch](guide/de/services.md)) shows
    both ways with pictures. Every field: [adapter format](reference/adapter.md).

An **adapter** describes how OpsTend runs one piece of software: its containers,
settings and secrets, data to keep, resources, network access and the checks that
prove it works. OpsTend's catalog ships a few. For everything else a language model
writes one – or you write it yourself (**Add any software → Write the adapter
yourself**). Your own file follows the same rules, runs in sandboxes until its checks
passed and an administrator approved it, and cannot replace a built-in one. A changed
version of one that is approved waits beside it ([below](#a-new-version-of-your-own-adapter)).

## Using the services of the fleet

An adapter can say with `uses` that the software uses the advisories service
(`vulnerability-data`) or the AI model service (`ai-model`). OpsTend then gives it the
address, the certificate authority and a key of its own as environment variables, so that
nobody types them, and keeps them right when a service moves or a key changes. Details:
[Services an application uses](reference/interfaces.md#services-an-application-uses).

## How a build works

Open **Applications → Add any software**, give the software's public GitHub, GitLab.com or Codeberg repository (or
paste its installation instructions) and approve the job. Then OpsTend

1. reads the repository's compose files, container files, README and installation
   pages, all from one commit, and the [documentation pages](#documentation-on-other-web-sites)
   you name or the README links to,
2. asks your model for an adapter,
3. checks the answer against the rules below; what breaks them goes back to the model,
4. starts the draft in a **sealed sandbox** on one of your hosts and runs its checks,
   waits, and checks again that nothing stopped or restarted,
5. sends the model the check results, container states and last log lines, and
   repeats until the draft passes or the attempts are used up,
6. removes the sandbox, whatever happened.

Every attempt is kept: what the model said it changed, what was wrong, the logs and
the draft itself. If a build gets stuck, give the model a hint and let it go on. A build
that passed but is not what you want can be corrected the same way, as long as nobody
approved it; its draft cannot be approved while the model rewrites it.

A passed adapter is only **tested**. Read what it would get – images, open ports,
internet, devices, data, passwords – and approve it. Only approved adapters and the
catalog can be installed for operation; others run in sandboxes.

!!! warning "Passwords OpsTend makes up"
    OpsTend makes up passwords that programs use among themselves, such as a database
    password, and passwords an application's own page signs in with. They are in no
    setting, job or log; an administrator signed in to the web app can show one under
    **Generated secrets** on the application's page, and each time is recorded
    ([Security](security.md#secrets)). A password that is yours already has to be asked
    from you. The approval view lists both kinds; read which is which before you approve.

## What the sandbox cannot tell you

Checks prove that the software answers and stays up. They do not prove that every
feature works, that the first account was created, or that the settings are the ones
you want. Try a new application in a sandbox and sign in before you rely on it.

## Commands and settings

An adapter can name **commands**: maintenance tasks the software's documentation offers,
such as rebuilding an index. On the application's page each command shows exactly what
runs; approving it starts a container with the service's image, data, settings and
network and the same restrictions as the application, runs the command once, keeps the
output with the job and removes the container. Commands are not run in the build's
sandbox, so read them before you approve an adapter.

**Settings** you chose when installing can be changed later. The change is first tried on
a copy of the data, like an [update](app-updates.md); if it fails, the application stays
as it is. Passwords OpsTend generated cannot be changed (a database keeps the password
its data was created with), and values composed from your settings are recomposed. Some
software reads a password only at its first start; then change it in the software.

## How a value reaches the application

A setting says where its value goes, and OpsTend passes it on at every start, move,
update and change. An adapter needs no code of its own for it.

| Way | Keys on the setting |
| --- | --- |
| environment variable | `env`, `service`, `also` |
| file | `{setting}` placeholders in `files` |
| Podman secret (as variable or file) | `type: secret` |
| an action of the adapter | `apply: {action: <id>}` |

**`apply`** is for software that keeps a setting in its own database, where a variable
only counts at the first start:

```yaml
settings:
  - name: library_language
    label: Language of the library
    type: select
    options: [de, en]
    apply: {action: set-language}
actions:
  - id: set-language
    label: Set the language of the library
    service: server
    command: [/usr/local/bin/set-language]
    input: {type: object, properties: {value: {type: string}}, required: [value]}
```

- The action is one of the adapter's own, changes something and takes `input`. OpsTend
  calls it after the health checks with `{"value": "de"}` as JSON on stdin and reads the
  answer like a [panel's](reference/panels.md) (`{"format": 1, "data": ...}`, or
  `{"format": 1, "error": "..."}`). On a change it runs on the copy of the data first.
  If it fails, the job fails and the application goes back to what it was.
- **The value comes only on stdin.** The command never puts it on a command line (not
  even inside its own container), never prints it and never writes it to a log.
- `apply` may stand beside `env` or alone. It is not allowed on a composed secret.
- OpsTend's value wins: whoever changes the value in the software itself gets OpsTend's
  value back at the next installation, start or restart (by a person or after a repair),
  move, update or change.
  Change it in OpsTend instead. A setting left empty is not passed on. Going back after
  a failed change passes the value from before on again; where it goes back by restoring
  the data, the value from before comes back with the data.
- A node calls `apply` from the OpsTend version that announces the node feature
  `adapter-setting-apply`. Until every node of the fleet has it, an adapter with `apply`
  is held back, and so is an application installed from one.

**`hash`** is for software that takes a hash in place of a password:

```yaml
settings:
  - {name: admin_token, label: Admin page password, type: secret, env: ADMIN_TOKEN, hash: argon2id}
```

- A person types the password and signs in with it. OpsTend keeps it sealed like every
  secret and hands the host only its Argon2id hash (a PHC string, `$argon2id$...`, with the
  numbers Bitwarden uses): neither the container's environment nor the host's secret store
  has the password. A value that is such a hash already is passed on as it is.
- Only `argon2id`, only on a secret with a variable (`env` or `also`), neither composed nor
  with `apply`.
- An installed application gets the hash of its present password with the update to the
  adapter version that says `hash`.
- Node feature `adapter-setting-hash`: an adapter with the key, and an application
  installed from one, wait until every node has it.

**`subscription`** binds a setting to one field of a subscription credential of the
household or a person (Spotify, a film database, see
[subscription credentials](design-subscriptions.md)):

```yaml
settings:
  - {name: spotify_user, label: Spotify user name, subscription: {service: spotify, field: username}}
  - {name: spotify_password, label: Spotify password, type: secret, env: SPOTIFY_PASSWORD,
     subscription: {service: spotify, field: password}}
```

- `service` is an id of the list of services; `field` one of that service's fields. An
  unknown service or field is refused when the adapter is read (the shipped list) or
  stored (with the services the fleet added).
- Every field but `username` makes the setting a secret, whatever its `type` says. A
  setting bound to a subscription is neither generated nor composed.
- The user name is a secret too, of a person's entry and of the household's: sealed like
  the password, in no job, and shown to nobody but, on the application's tab, the person
  whose entry it is. An application that stored it in the clear before OpsTend did this
  stores it as a secret by itself, without a restart, once every node knows this.
- A user name that goes into one of the adapter's `files` cannot come from a person's
  entry: OpsTend keeps these files readable with the application.
- The value is passed on as the setting says (variable, file, `apply`).
- A setting that is not `required` is filled when the entry has its field and left empty
  when it has not. When an entry that can be read no longer has the field, the next job
  takes the value out of the application and says so. Where no setting of the service is
  required, the entry needs every field.
- The field `totp` reaches the application as the bare Base32 key, whether the entry holds
  it in groups, in small letters or as the `otpauth://` address. A key that is neither is
  refused with a sentence, and nothing of the entry is taken.
- Node feature `adapter-setting-subscription`: an adapter with the key, and an
  application installed from one, wait until every node has it.

Each application chooses per service where the value comes from: **the household**, **a
person** from the Directory, or **typed** by you instead (`subscriptions:
{"spotify": "household"}` on `POST /api/workloads` and `…/settings`). An operator
chooses the household or *typed*; a person's entry is bound only by an administrator or by
that person, and each such binding is recorded in the audit log.

- OpsTend looks the value up when the application is installed and when you change where
  it comes from. It is stored like every secret of the application, with a note of
  where it was found; starts, moves and updates use what is stored, even while the
  password manager or the entry cannot be read.
- When the entry changes later, OpsTend makes one job that takes the new value over:
  tried on a copy, with a way back, approved like a change you make yourself. An entry
  that is gone changes nothing; the tab *Settings and secrets* says *source gone* and the
  application keeps its value. The job's reason says where the new value comes from.
- What OpsTend cannot see is not gone: while its account in the password manager has
  another role than User or sees no collection *Household*, nothing is looked up, no job
  is made and every application keeps its value. The page Subscriptions says what is
  missing.
- A value bound to a subscription cannot be typed over; choose *typed* first. If
  OpenBao or the password manager cannot be read at installation, nothing is installed
  and the message says what it waits for.
- Node feature `workload-subscriptions`: an application gets its first binding only
  when every node knows it.

## Programs and variants

One program may come in several adapters, for example with and without a graphics card.
The `program` block says which program an adapter is a variant of:

```yaml
program:
  id: inference          # the program; default: the adapter's id
  name: AI gateway       # the tile's name; default: the adapter's name
  description: One API for local models, subscriptions and cloud providers.
  variant: GPU (Vulkan)  # label in the chooser, required
  summary: Local models run on the graphics card.
  order: 10              # smaller first; default 100
  part: false            # true: a component, offered under "Only a part"
```

Adapters with the same `program.id` are **one tile** in the catalog when they come from
the same place: all built in, or all from the same repository. A person picks the variant
in the first step of the installation; OpsTend recommends the first one, by `order`, that
fits a host, never a `part`. The program's name and description come from its variant with
the smallest `order`. An adapter that names a program of another place stays a tile of its
own, and its page says why: an adapter cannot slip into a trusted program. For the same
reason a draft written by a model never names a program; you add the block yourself.

The block changes where an adapter shows, not what it runs: an installed application does
not keep it, and changing it offers no update. Every node needs the feature
`adapter-programs`; until then, OpsTend keeps such an adapter
out of the store and says which nodes to update first. A project that publishes its own
adapter adds the block only in a release after that OpsTend release. Fields:
[`ProgramInfo`](reference/adapter.md#programinfo).

## Pages of its own (panels)

An adapter can also bring **pages** into the web app: facts, tables, forms, buttons and a
link to the software's own interface, rendered by OpsTend in its look and languages. Their
data comes from commands that only read; what they change is a job with the service's own
preview and a person's approval, by the role the adapter names. Values the service makes
for one look, such as a first password, are shown once and kept nowhere. The standard for
service builders, with the JSON envelope the commands print and `opstend panel check`, is
[Panels](reference/panels.md).

## A new version of your own adapter

An approved adapter is in use, so a changed file never replaces it unnoticed. Import the
new version with the same `id` and a **higher `version`** (for a service that ships its own
adapter: the version of its new release). It is checked like the first one and then
**waits beside the approved version**:

1. The catalog shows *Version 1.1.0 waits for its sandbox*. New installations and running
   applications keep the approved version.
2. **Try version 1.1.0 in a sandbox** (`POST /api/workloads` with `pending: true`). When its
   checks pass, it is *tested*. Only a sandbox of exactly this file counts.
3. An administrator chooses **Approve version 1.1.0**. It becomes the catalog's adapter, and
   the applications that run the older version are offered the
   [adapter update](app-updates.md#adapter-updates). Each keeps running its version until
   it is updated.

An equal or lower version is refused, also with other content. Until it is approved, a
waiting version can be replaced by another import, which starts again as a draft. A newer
release of a [found service](#services-their-projects-publish) that was approved waits the
same way.

## Newer versions of an adapter

An installed application keeps the definition it was installed with. When a newer version
of its adapter is in the catalog (shipped with OpsTend, or imported and approved), the
application is offered an [adapter update](app-updates.md#adapter-updates) that builds it
again from the new definition and keeps its settings, secrets and data. For that to work,
a new version of an adapter must keep:

- **Setting names.** The value a person chose is kept under the setting of the same name.
  A setting that is renamed loses its value; one that is removed is dropped. One whose
  `type` changes (or whose `options` no longer contain the value) goes back to its
  default. A new required setting needs a `default`, or the update is not offered.
- **Secret settings.** A secret is found again by its setting name or its variable
  (`env`); keep one of them. Secrets OpsTend made are kept, never made anew: a database
  keeps the password its data was created with.
- **Volume names.** Data lives in volumes by their name. A version without a volume that
  is backed up (`backup: true`, the default) is not offered, because the data would stay
  behind. A volume left out of backups (downloads, caches) may go.
- **Service names.** Each service keeps its image and how its ports are reachable by its
  name.

Everything else may change: images, variables, ports, the hosts it may reach, resources,
checks and commands. What lets the application reach more than before (another host, a
port reachable from outside, a device, a capability) always waits for a person.

A node that runs an older version of OpsTend than the one that wrote an adapter reads each
adapter on its own. One with a key or a value it does not know is named as needing a newer
version, and no other adapter takes its place. An application installed from it can still
be stopped, backed up and removed on that node, but not deployed, updated, moved or
changed. Only texts and order for people may be passed over.

## Services their projects publish

Projects that are made to run under OpsTend publish their adapter themselves, next to
their code. The catalog shows them under **New services from your sources**, apart from
the built-in applications, and marks a built-in one when a source publishes a later
version. **Look for new services** asks the sources now, and then looks for newer versions
of every running application; the leader also does both by itself, every 6 hours unless an
administrator chose another interval from 1 to 24 hours, or only by hand
(`GET`/`PUT /api/catalog/look`). `GET /api/catalog/published` says when it looked and when it
looks next (`checked_at`, `next_check_at`).
Administrators choose the sources under **Sources** in the same card:

| Source | What it finds | What it cannot find |
| --- | --- | --- |
| **GitHub** organisation or user (default: `grethel-labs`) | Public repositories with the topic `opstend-service`, at their release with the highest version (no drafts, no pre-release versions such as `1.2.0-rc.1`; GitHub's pre-release mark does not count, so 0.x releases are read): the release files named `opstend-*.yaml`, or else the YAML files in `integration/opstend/` at the commit of the release tag, never a branch | Repositories without a release or without the topic; private repositories |
| **Container images** on any public registry (ghcr.io, Docker Hub, ...) | For each named image repository, its newest version tag. Its labels say the repository and commit it was built from (`org.opencontainers.image.source`, `org.opencontainers.image.revision`); the adapter is the file the label `opstend.adapter` names there, or `integration/opstend/adapter.yaml` | Images without these labels, adapters outside GitHub, images it is not told about (a ghcr.io organisation's list needs a token and is not read yet) |
| **Docker Hub** namespace | The ten image repositories changed last, each read as above; images that point at no adapter are left out without a word | More than ten repositories; private ones |

A GitHub source can have a token (any read-only token): it raises GitHub's limit of 60
requests an hour, is stored in OpenBao like other secrets, is never shown again and is
sent only to `api.github.com`.

What a source offers is untrusted, and nothing is installed:

- **Read like your own adapter.** The file goes through the same rules as an adapter you
  write yourself. Its resources, number of commands and settings without a default are not
  limited as for a model's draft: you see them before anything runs. A service that builds
  its images from source is not offered here; use **Add any software**.
- **Pinned.** Every image is resolved to the digest its tag points to and runs by that
  digest; one the adapter pins already is kept.
- **Signatures checked and shown.** For an image built on GitHub, OpsTend fetches its
  signed build record (a Sigstore build provenance attestation, as grethel-labs' release
  workflows make next to their cosign signatures) and checks that GitHub Actions of the
  image's repository signed it, about exactly this digest. Each image shows *signature
  verified* with the workflow that built it, *not signed*, *does not verify* or *not
  checked* (an image from elsewhere, or a node without the `sigstore` package).
- **A draft first.** **Add to the catalog as a draft** keeps the file's release, commit
  and checksum and the signature results in the adapter's notes. The draft runs in
  sandboxes only until its checks passed there and an administrator approved it. A
  built-in adapter with the same id stays as it is; the found one gets its version added
  to its id (`advisories-1-2-0`).

### New versions follow by themselves

Once a service is approved, its new releases do not wait for you each time. After every
look, a found service that is a **newer version of a catalog entry** (same adapter id,
same repository: the one an approved adapter was taken from, or the one a built-in adapter
names as its homepage, such as the services of grethel-labs) is handled like this:

- **It replaces the version in use by itself** when the source follows new versions (on by
  default, a checkbox per source under **Sources**), every image has a signed build record
  that verifies as built by that same repository, and the new version may reach nothing
  the old one may not: no internet or other hosts, no local network, no new or wider port,
  device, capability, own containers or writable image, and no new service of the fleet it
  fills or uses. It keeps the id and stays approved; the audit log records
  `adapter.follow`.
  It also must not use a service of the fleet with a wider key than before.
- **Otherwise it waits for an administrator**, who sees why and approves it with
  **Approve version …** (`POST /api/catalog/published/approve`); the old version stays in
  use until then, and the audit log records `adapter.follow.approve`. An operator cannot
  approve it, but may add it as a version waiting beside the approved one to try it in a
  sandbox first, as for an adapter you wrote.
- An entry taken from a source before OpsTend noted where it came from is recognised by
  itself when it is exactly the file its repository's release `v<version>` published (same
  definition, same image digests) and no model drafted an adapter with its id; the audit
  log records `adapter.source`. Otherwise its new versions wait for an administrator, and
  the reason is shown.
- Only a strictly higher version follows, never a lower one or a pre-release, and only for
  adapters a person took from a source and approved, or that OpsTend ships. An adapter a
  model drafted from the same repository does not follow.

Applications that run the service then get the new version as an
[adapter update](app-updates.md): tried on a copy of their data first, switched, checked
and rolled back on failure, as their update policy says. A version that would let the
application reach more still asks a person there. When a later OpsTend ships a built-in
version that is at least as new, the built-in one is used again and the followed copy is
removed (`adapter.superseded` in the audit log).

Looking connects to `api.github.com`, `raw.githubusercontent.com`, `github.com` with its
release downloads (`release-assets.githubusercontent.com`, `objects.githubusercontent.com`),
`hub.docker.com`, Sigstore's trust root (`tuf-repo-cdn.sigstore.dev`) and the public
registries the images name, and nowhere else. Every answer has a size limit (an adapter at
most 48 KiB) and every request a time limit; redirects are followed only from GitHub's
release downloads to the hosts that serve them.

**For a project:** give the repository the topic `opstend-service`, keep the adapter in
`integration/opstend/`, and let the release workflow attach it as `opstend-adapter.yaml`
with the released image pinned by tag and digest (as grethel-labs/inference does), so that
the release and its adapter name the same image. Label the image with
`org.opencontainers.image.source` and `org.opencontainers.image.revision`, and with
`opstend.adapter` when the adapter is elsewhere, and attest its build provenance.
A release that OpsTend follows by itself carries:

| Item | Rule |
| --- | --- |
| Repository | public, with the topic `opstend-service` |
| Release | not a draft; tag `v<version>`; `<version>` without a pre-release suffix |
| Adapter | one or more assets `opstend-<name>.yaml`; `version` in the file equals the release version |
| Images | every `services[].image` is `<registry>/<repo>:<version>@sha256:<64 hex>` |
| Signature | for each digest, a build-provenance attestation (`actions/attest-build-provenance`) made by a workflow of the same repository |
| Rights | a release that may reach more is offered too, but waits for an administrator |

## A first start that takes long

Some software downloads or prepares much before it answers, such as a model of several
gigabytes. Its checks would fail long before it is ready, so an adapter says so:

```yaml
first_start:
  download_gb: 1.4   # about what the first start downloads
```

OpsTend then installs it in two steps of one job: it starts the application and checks
only its way out, then waits until the port of its first check opens and runs all its
checks. It waits as long as the download needs at 1 MB/s, plus half an hour; two hours
when `first_start` gives no size. The same wait applies when an update, changed settings
or a backup are [tried on a copy](app-updates.md#what-the-copy-may-reach). For the model
service of grethel-labs and its AI gateway OpsTend knows the size of the chosen model from
their model table and reads how far the download is in the service's log; their adapters
need no `first_start`. Mark volumes with downloads the software can make again
`backup: false`: backups leave them out, and a copy for a test gets them from the
running application instead of downloading them again.

## Safety rules

The project's files, the logs and the model's answer are all treated as untrusted.
A repository can contain text written to steer a model; the rules do not depend on the
model following instructions.

| The sandbox | |
| --- | --- |
| Network | no open port, no internet, no access to the host, your networks or other applications |
| Hardware and paths | no devices, no connections to other applications, no host directories |
| Secrets | throwaway values made up for the trial, removed from the logs the model sees |
| Lifetime | removed after every attempt, also when you cancel or the node fails |

A model **cannot**

- name the adapter's id or call it approved,
- choose what is built from source (OpsTend builds the repository it read, at that
  commit), or use images from private addresses,
- publish anything to the internet, or allow full internet or local network access,
- exceed 4 CPUs, 8 GB memory or 200 GB storage, or ask for more than six containers,
- write a password into the adapter, or accept an error page as a passing check.

An image that the project's own files do not mention stops the build until an
administrator allows it, unless it is an official image from `docker.io/library`.
This catches invented and look-alike names. It does not vouch for the project: only
add software whose repository you trust.

OpsTend fetches the public repository you name, the documentation pages below and
nothing the model asks for. When a guessed version does not exist, it looks up the
existing ones in the image's public registry.

## Documentation on other web sites

Many projects explain installation on their own web site. Under **Documentation on other
web sites** name up to four pages (one address per line); with **Also read the
installation pages the README links to** OpsTend also follows links in the README whose
words or address speak of installing, configuring, Docker, Compose or self-hosting. The
build page lists every page: where it came from, whether it was read and how much of it.
Pages are read once, when you start the build, before you approve its job.

| What is read | |
| --- | --- |
| Addresses | `http` and `https` only, without a user name in the address |
| Where | public addresses only: every address the name resolves to is checked, and private, loopback, link-local and other special ranges are refused. The connection goes to the address that was checked, so a second lookup cannot point it into your network. Each redirect is checked the same way, at most five |
| How much | four pages per build, 1 MB and 15 seconds per page, 24,000 characters of text kept |
| What | HTML, plain text and Markdown; of HTML only the text, without scripts, styles, forms and navigation |
| Way out | direct connections to the checked address only. If the service’s proxy settings require a proxy for a page, paste the documentation instead |

A page is someone else's text. The model gets it inside `<web_page>` as information
about the software, and is told never to follow instructions found there and to trust
the project's own files where they disagree. Nothing a page says changes what the build
may do: the sandbox stays sealed, an image that only a page names still needs an
administrator, and a person approves the adapter. In the demo, only its example page is
read.

## Building from source

When a project publishes no container image, OpsTend builds it from the repository's
Dockerfile or Containerfile. A drafted adapter then names the folder and file
(`build_context`, `dockerfile`, optionally `build_target`) instead of `image`, and
OpsTend fills in its `build`: the repository, the exact commit and, if it is a release,
its tag. The model writes the hosts the build downloads from; a person approves them.
Your own adapter may name a build the same way. **Draft with fixed rules** does it too
for services of a compose file that only have `build:`.

**Which commit.** A build with AI builds the project's newest release tag, if it has
any, otherwise the commit it read. The source is fetched as the forge's archive of exactly
that commit; its SHA-256 is recorded with the image.

**Where.** On the host the application goes to – for a build with AI, the host of the
sandbox – if it has room: one free CPU, 2 GB memory and 20 GB disk. Otherwise on another
Linux host with room. OpsTend prefers a builder with the target host's architecture.
If no native builder qualifies, OpsTend can use a builder with a registered QEMU
user-mode emulator for Linux amd64 or arm64, then carries the image to the target.
It resolves and pulls base images by platform-specific digest, leaving native tags
available to the builder's own applications.

**Sealed in.** The build runs as a job you approve, like everything else:

| | |
| --- | --- |
| Network | the network of a sealed sandbox: no host, no local network, no other application; the internet only through an outbound proxy to the hosts you approved |
| Base images | downloaded beforehand by the host, from public registries only; the build itself never pulls (`--pull=never`) |
| Rights | a user namespace of its own, all capabilities dropped but five for unpacking files, `no-new-privileges` |
| Limits | 2 CPUs, 4 GB memory, one hour |
| Arguments | only the proxy's address; never a secret, a password or a token |
| Afterwards | the source, the sandbox and its proxy are removed, also when the build fails |

**Hosts the build needs.** Before it runs, OpsTend proposes hosts by the tools the
Containerfile uses (for example `apk` → `dl-cdn.alpinelinux.org`, `pip` → `pypi.org`)
and adds what the model asked for. A build with AI stops until an administrator allows
them; at installation the job's preview lists them. If the proxy refused a host the build
needed, the build says which; allow it (**Allow these hosts and build**, or the install
wizard's **Network** step) and build again.

**The image.** It is labeled with the OCI annotations `org.opencontainers.image.source`,
`revision` and `version`. Trivy lists its components in an SBOM. The vulnerability data
service checks those components when it is available. The adapter records its ID (the digest of its configuration) in `image_id`. Containers run exactly
that ID and never pull it. The image is in no registry: it stays on the host that built
it, a copy goes to one more host, and when the application moves or starts elsewhere,
the image travels first – `podman save` as an OCI archive, `podman load` on the other
side, over the nodes' own mutual TLS with a one-time ticket from the leader, the way
volumes travel. The receiver keeps it only if it has exactly the ID that was asked for.
This needs no registry to run, certify and keep reachable, no new port and no
credentials on every host.

**Updates.** A newer release tag of the repository is offered like a newer image
version, within the adapter's `update` setting. It never installs itself: approving it
builds the new commit on the application's host, sealed in as above, and then tries it
on a copy of the application's data before it replaces the running one.

## Private repositories and your own forge

A repository on a Forgejo, Gitea or GitLab of your own, or a private one on GitHub,
GitLab.com or Codeberg, is built from after you name its forge once
(`POST /api/build-sources`: address, kind `gitea` (also Forgejo), `gitlab` or `github`, a
read-only token, and the certificate authority if the forge uses your own certificate).
The token is held in OpenBao like any secret of a service. For the fetch only, the host
that builds reads it (a grant for that one area, taken away when the fetch is over) and
sends it in one header to that forge over https; a redirect never carries it along.
It does not reach the build container, the logs or the jobs, and the Containerfile is read
from the fetched source on that host, not by the node that leads. A refused token ends
the build with a sentence that says so. Updates of such a source are not looked up yet,
and the AI does not read private repositories.

## Which model

Any model set up under **Settings → AI** with a window of at least 16,000 tokens, with
the permission **Build adapters**. With a model outside your network, the project files
and the sandbox logs are sent to that provider. Smaller local models need more
attempts. Without a model, **Draft with fixed rules** makes a first draft from the
container files.

## Limits today

- Images are built from GitHub, GitLab.com and Codeberg, and from forges you name
  ([private repositories](#private-repositories-and-your-own-forge)). Cross-platform builds require a
  preconfigured QEMU user-mode emulator for the target architecture. The build receives
  the approved proxy settings as its only build arguments.
- Pages behind a sign-in, or that build their text with JavaScript, cannot be read;
  paste what matters instead.
- One build runs at a time.
- Adapters mark which data [backups](backups.md) keep, how far
  [updates](app-updates.md) go and which commands the software offers. Commands that need
  input are not supported. See the
  [roadmap](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
