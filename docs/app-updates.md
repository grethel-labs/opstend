# Application updates

**English** · [Deutsch](de/anwendungs-updates.md) · [Français](fr/mises-a-jour-applications.md) · [Italiano](it/aggiornamenti-applicazioni.md) · [Español](es/actualizaciones-aplicaciones.md)

OpsTend looks for newer versions of the images each application runs every 6 hours by
default (every 1 to 24 hours, or only when asked: `GET`/`PUT /api/catalog/look`), and when
you press **Look for new versions** on its page; **Look now** in the catalog
(`POST /api/catalog/published/look`) also checks all running applications afterwards.
It installs them safely, and with the rule *autonomous* it first reviews them on a copy
([autonomous updates](#autonomous-updates)).

## What counts as an update

| Kind | Meaning | Installed |
| --- | --- | --- |
| Rebuilt | the same tag now points to a new image, often security fixes in its base | by itself, in the maintenance window |
| Fix release | `2.2.3` → `2.2.5` | by itself, in the maintenance window |
| Newer version | `2.2` → `2.3` | after you approve |
| New major version | `2.x` → `3.x` | only when you choose it yourself |
| Newer than the adapter allows by itself | `2.2` → `2.3` when its `update` field is `patch` | only when you choose it yourself |

A newer version has to be a tag of the **same shape and variant**: `2.2.3` may become
`2.2.5` or `2.3.0`, never `2.4` or `2.3.0-alpine`. Pre-releases are ignored. How far
newer versions go by themselves (`patch`, `minor`, `none`) is set by the adapter's `update`
field. With `patch`, newer versions are still shown, for you to choose.
Set **Install updates** on the application to *Always ask* or *Do not offer by itself*.
"By itself" follows your automation policy: the rule for security patches for the first
two kinds, the rule for upgrades (asks by default) for newer versions. The kill switch
stops both.

Every offer names the exact image: the tag **and the digest** the tag pointed to when
OpsTend looked (`ghcr.io/acme/notes:2.3@sha256:…`). The preview shows the start of that
digest, and the approval covers exactly those bytes. If the registry check finds the tag
at another digest before you approve, the preview is out of date and the approval is
refused; if the tag moved after you approved, the update stops before anything changes
and says so. An image named by its digest (every system service's) stays named that
way after the update; one named by its tag alone keeps its tag and runs the approved
digest.

## What is inside a newly offered image

After OpsTend has stored an offer, it checks every newly offered registry image for
[embedded secrets and image settings](security.md), in the background, on the application's
host. The preview of the update says what it found, for exactly that digest: the rule, where
in the image, the severity and the image ID, never a value; and which settings the deployment
overrides or limits.

The image that runs now is checked too, once. A finding with the same rule in the same file as
there, no more often, is listed apart: whether the value is the same is not known, because no
value is ever kept. Version numbers in the path do not count. Everything found in the image
configuration (environment, history) is always listed as new. Only new findings are sent as a
notification after an update nobody approved. Without a check of the running image, everything
is new.

**Good to know:** the host downloads a newly offered image already for this check, not only
when you approve. What was downloaded only for the check is removed right after it (approving
downloads it again), and an image a container uses is never removed. Each digest is checked
once per platform, one image at a time on a host. The look follows the catalog's look
schedule. A check that is still running, failed or was not possible never holds back or delays
an offer: the preview says that the image was not checked, and you can approve all the same.
The update OpsTend proposes by itself waits for the check, so that the job you approve says
what is inside the new image; at the latest after the scanner's time limit (45 minutes) it is
proposed without a result. You can update by hand at any time.
A release built from source is checked when it is built, which is after you approve its
update. An adapter update to a version already built says what that build found in its
images.

## Release notes and security advisories

Under **Versions** on an application's page, every offered version (not a rebuild) has
its **release notes**: the releases of the application's source repository after the
running version and up to the offered one, collapsed, newest first. Above them, the
**security advisories** of the application's own software that the running version is in.

**Where the source comes from.** From the image's label or annotation
`org.opencontainers.image.source`, read from its registry for the image that runs. Without
one, from the adapter's `origin` or `homepage` when it names a supported public repository, and only
for the adapter's own software: the adapter has one service, or the image is named like
the repository (a database beside it is not). A label that names a repository which only
packages the software is not its source: those of Docker's official images
(`docker.io/library/…`, built in `docker-library/…` and similar repositories), `bitnami/containers`
and `linuxserver/docker-…`. Then the adapter is asked as above, and otherwise the card says
that the label names a packaging repository.

Every offered version (other than a rebuild) shows either its release notes or why there
are none: no source, a packaging repository, an unsupported source, a repository without
releases for these versions, not read yet for this version, or the reason the last look
failed.

**Which releases belong to a version.** A release's tag names a version (`v1.2.3`,
`1.2.3`, `release-1.2.3`, `app@1.2.3`); pre-releases, drafts and tags that are no versions
are left out. A version is compared as far as the image tag names it: after the tag `1`
comes `2.0.0`, up to the tag `2` goes every `2.x`. With more than eight releases in
between, the newest seven and the first one after the running version are shown and the
rest are counted.

**How they are read.** The leading node reads them when it looks for new versions, from
the release APIs of GitHub, GitLab.com and Codeberg. Without an account GitHub answers 60 questions an
hour per address; when they are used up it reads the Atom feed of the releases instead,
which lists the newest ten, and says so. If the matching releases have no notes, OpsTend
looks for version headings in `CHANGELOG.md`, `CHANGES.md` or `HISTORY.md` at the root of
the repository's default branch. Answers are kept for six hours in `cache/upstream.json`
in the node's data directory (at most 400). GitHub release API requests revalidate with
their ETag. Every request has a time-out of 15 seconds and at most 4 MB.

**Plain text only.** Release notes are text written by others. OpsTend keeps them as plain
text (the HTML of the feed becomes text), at most 20,000 characters per release with a link
to the rest, and gives them to a model only under the rule *autonomous*, cut and fenced
as data ([what Zorec may do](#what-zorec-may-do)). The app never shows them as HTML: it shows a
small part of their Markdown as its own elements (headings, list items, quotes and GitHub's
alerts with a plain label, code spans, and links to https addresses only, which show where
they lead), and everything else as text.

**Marked lines.** Lines are marked by fixed keyword rules, without a model; the summary of
the collapsed notes names what they mention:

| Mark | A line mentions (any case) |
| --- | --- |
| Breaking change | *breaking*, *backward(s) incompatible*, *incompatible*, *no longer supported*, *removed support*, *drop(ped/s) support*, *action required* |
| Migration | *migrate(s/d)*, *migration(s)*, *migrating*, *upgrade guide/notes/steps/instructions*, *schema change*, *manual step(s)/action/intervention*, *before upgrading* |
| Security | *security*, a CVE or GHSA id, *vulnerab…*, *XSS*, *CSRF*, *SSRF*, *RCE*, *injection*, *exploit…* |

**Advisories.** For the running version, OpsTend asks the
[vulnerability data service](vulnerability-data.md) for the published security advisories
of the repository on GitHub and OSV's entries for the repository at the version's tag, and
counts one flaw once. The service asks GitHub and api.osv.dev and keeps each answer for six
hours; OpsTend asks neither itself. Each says which version fixes it and whether the offered version
does. They are matched only to an **exact** version: the image's label
`org.opencontainers.image.version` when it agrees with the tag, or a tag with three
numbers. For a pinned image with a floating tag, OpsTend can resolve the running version
from `org.opencontainers.image.revision`. It verifies the manifest against its digest
and looks for a single stable version among the newest 100 tags of the image's GitHub
repository that point at that commit. For a multi-platform image the revision must be
on the image index. If the running version still cannot be resolved, the card says so.

Each advisory becomes a **finding** of the application, of the same kind as the image
scan's, at the next [security scan](security.md): ranked with the others by the KEV
catalog, EPSS (both from the service) and whether the internet reaches the application.
When the advisories could not be read, the advisories and findings known before stay.
Without the service the card says *Vulnerability data unavailable since …: security
advisories are not known*, and nothing is concluded from the missing answer.

**What it changes about updates.** An advisory never installs anything that would not
install anyway:

- An offered update that fixes one says so in its reason (*Fixes the security advisories
  …*). It is a security update: whether it waits for the maintenance window follows the
  [setting for security updates](operations.md#when-security-updates-install); by
  default a known exploited flaw does not wait. Whether it installs by itself or asks stays
  as described above.
- A newer or major version that only a person chooses, and that fixes an advisory no other
  offer fixes, is proposed as a job **that always waits for your approval**, with what it
  fixes and the advice to read its release notes first. The same setting can make it
  urgent; it is still never installed by itself. *Do not offer by itself* turns this off.

**Without internet.** Nothing else depends on it: looking for new versions works as before,
and the card says why there are no notes or advisories (*The release notes could not be
fetched: …*, *GitHub has no repository …*, *The release notes source … is not supported*, *Security advisories could not be fetched: the vulnerability data
service: …*). OpsTend reads release notes directly from the source forge.

## Adapter updates

An application keeps the [adapter](adapters.md) definition it was installed with: what it
may reach, its checks, commands, resources, volumes, services and files. An image update
only swaps images, so a newer adapter (a new setting, another host its software must
reach) would never reach it. When the catalog has a newer version of the application's
adapter (one shipped with OpsTend, or one a person imported and approved), its page
offers an **adapter update** under **Versions**: the adapter version it runs and the
one offered, and what changes in plain words:

- images, by tag and digest, and new or removed services;
- new and removed settings, with the value each new one starts with;
- hosts it may reach in addition or no longer, the internet, the local network;
- new or removed ports and how they are reachable, new volumes and volumes no longer used;
- devices and capabilities, resources, checks, commands and configuration files.

Approving it builds the application again from the new definition and keeps what is
yours: the values of your settings, the secrets OpsTend made, the data volumes, the host,
the fixed address, its paths to other applications, and every choice you made against the
old definition (another host it may reach, more memory, how a port is reachable, a port
closed off). A setting the new version no longer has is dropped; one whose kind changed
(text that became a choice, for example) goes back to the new default. The preview says
both. A secret the new version adds is made up or composed by OpsTend, as at installation.

It runs [as every update does](#how-an-update-runs): a backup, the new definition on a
copy of the data first, then the switch, the checks, and going back to the old definition,
its images and the data of right before on failure.

**Images built from source.** A service the adapter builds from source has no registry
digest: the offer names its image by the ID the build made (`name:tag@sha256:…`, the
build in the sandbox of the new version), and says which commit of which repository it
is built from. Before the copy is tried, that exact image is carried to the
application's host from a host that has it. When no host has it any more, or the
version was never built, the adapter's commit is built on the application's host first
(a build of the same source already there is reused). An image from a registry in the
same adapter still needs its digest, as before.

**What the copy may reach.** The copy of the new definition gets the way out **the new
definition** describes, not the old one: software that needs a host only the new version
names (the model service downloads ClamAV signatures from `database.clamav.net` when its
setting `malware_scan` is on) would fail on a copy without it, and the test would say
nothing. That way out is never more than what you approve: a definition that may reach
more than the application could before always waits for a person (see below), and the
copy still never reaches the local network, the host or other applications. A host the new
definition no longer names is not reached by the copy either.

**When it installs by itself.** The same rules as for images, by what changes:

| What changes | Installed |
| --- | --- |
| Only images within fix releases (or a new digest) and checks | by itself in the maintenance window, by the rule for fixes |
| More way out (a host, the internet, the local network), a port reachable from outside, a device or a capability | **always after you approve it**, as a new major version |
| Anything else (settings, resources, ports that go, files) | by the rule for upgrades, which asks by default |

*Always ask* and *Do not offer by itself* on the application apply, and so does the kill
switch. An adapter update that did not work is not tried again by itself.

**Next to image offers.** An adapter update replaces the image offers it covers: for a
service whose image it changes, only the adapter update is offered. For an adapter shipped
with OpsTend no image is offered on its own while an adapter update waits: the images of a
system service (the model service, the AI gateway, the vulnerability data service, the
public entry, OpenBao) are tried together in the versions the adapter names, and a later
image is offered once the application runs that version of the adapter. For an adapter of
your own, images of services the adapter update leaves as they are are still offered. An
image newer than the new adapter's (an earlier image update went beyond it) is kept, and
the preview says so.

**Exact bytes.** The preview names every image by its digest. An adapter that names an
image by its tag alone gets the digest from the registry when OpsTend looks for new
versions; until then the offer says to look first. The approval covers the adapter
version and those digests: if the catalog has another version by then, or an image is
offered with another digest, the preview is out of date and nothing changes.

**Not offered** when the new version no longer has a volume that holds the application's
data, or needs a value for a new setting that has no default; the offer says why and what
to do. **Settings** of an application are those of the version it runs: a setting only a
newer version has is refused with *Update the application to adapter version … first*.

**System services.** After an adapter update (and after a change of settings, a restore
or a move) OpsTend reads the connection of the [model service](model-service.md) Zorec
uses again, as after its installation, and that of the
[vulnerability data service](vulnerability-data.md#https). For the vulnerability data
service on plain HTTP, the adapter update is the switch to HTTPS on its card: the same
job, which also reads its connection and moves the scan to it. Under the rule
*autonomous* that job carries the review it rests on and installs only the version and the
images that were reviewed; a version Zorec adapted waits for a person here.

## How an update runs

1. The application is [backed up](backups.md).
2. The new version starts **in a sealed sandbox on a copy of that data** and must pass
   the application's checks and stay up. A database migration that fails, fails here.
   The running application is not touched (see [what the copy may reach](#what-the-copy-may-reach)).
3. One more backup, after which the application stays stopped, so nothing is written
   in between.
4. The new version starts and is checked again.
5. If that fails, OpsTend puts back that last backup and **exactly the images that ran
   before**, identified by digest, not by whatever their tags point to by then.

Changed [settings](adapters.md#commands-and-settings) and an image of your own for the
public entry are tried the same way.

**A stopped application** is updated too, and stays stopped; the preview says so. The new
version is still tried on a copy first. Then the containers are created from it and not
started, so steps 3 and 4 do not apply. Settings that are passed on through an action, and
the checks of the application itself, follow when someone starts it. OpsTend never
updates a stopped application by itself.

Whoever stops an application for a while can say why
(`POST /api/workloads/{id}/actions` with `"action": "stop"` and a `reason`). The preview
of its next start then names who stopped it, when, with which job and that reason, so that
nobody starts it into a running test by accident. Without a reason it says that as well.

**When no trial is possible.** An application whose downloads (volumes with
`backup: false`, such as the models of an AI engine) do not fit on its host a second time
cannot be tried on a copy: the copy would have to download them again onto the same disk.
Then nothing changes, and the update says *No trial on a copy was possible* and why (for
example *A copy needs 36.0 GB; the host has 20.0 GB free and keeps 2.0 GB of that for its
applications.*). It offers **Update without a trial**. That job says so in its preview,
waits for a person and is never approved by the policy, by Zorec or another AI, by an API
token or by a link in a message: only a person signed in to OpsTend can approve it. The
backups before the update (step 1 and step 3) and going back on failure (step 5) stay as
they are. Where the downloads fit by the time it runs, the trial runs all the same.

**When the server has no memory for the copy.** The copy runs beside the application.
Before anything is built, loaded or backed up, OpsTend compares the memory the
application holds just now, plus 256 MB, with what its server has free. Where it does
not fit, nothing is changed and the job says both numbers. Free memory on the server, or
stop the application, update it and start it again. This says nothing against the new
version, so it is not counted towards giving up on it. Changes of settings are not
checked: they cannot be made to a stopped application. The check is made where Podman
runs the application on the server itself; shared memory counts where OpsTend's agent
there can say it, what the kernel holds for the application does not. Where either number
cannot be read, the trial is made as usual.

**Proxmox containers** are tried on a copy that cannot reach the internet, and their
updates wait for a person ([how](backups.md#applications-in-proxmox-containers)).

**The data stays the application's to write.** Every container runs in a user namespace
of its own (`--userns=auto`), and its files belong to host IDs of the range Podman gave
it. A container made again (an update, going back, a stop and start, a rebuild) may get
another range, because ranges freed meanwhile shift where the next one fits. So OpsTend
creates the container, moves the volume's files from the range it recorded to the new
one (each file keeps its user and group inside the container, set-ID bits, file
capabilities and ACLs come along), and only then starts it. Until then the volume is
closed to every container, so a start in between (after a reboot, for example) cannot
write beside half-moved files. If the job ends in between (the host restarts, its agent
stops), the application shows as failed and someone has to start it: the start first
finishes the move and opens the volume (a container Podman started at boot is stopped
for that). OpsTend does not yet do this by itself after such a crash. When step 4 has run, a short
check writes and removes a file in each volume as root of the container; if that fails,
the update counts as failed and goes back (step 5). Where nothing recorded the range
(data that already belongs to a range nobody wrote down), OpsTend changes nothing and
says so. Such data is what an OpsTend before this change left behind: when an
application then fails its checks, OpsTend looks at its volumes and, where all their
files belong to one earlier range it can tell from the volume's own folder, offers the
job **Give … its data back**. Its preview names each volume with the number of files and
their size; it always waits for a person, whatever the policy says. The job stops the
application, moves the files to its range as an update would (each keeps its user
inside the container), starts it and checks that it can write. Where the files fit no
single range, nothing is offered; restoring the newest backup gives the data its right
owner.

## What the copy may reach

The copy gets **the same way out as the application, and nothing more**:

| The application in operation | The copy |
| --- | --- |
| No internet | no internet |
| Only the hosts of its allowlist | the same hosts, through an outbound proxy of its own with the same allowlist and image |
| The internet | the internet |
| May reach devices in your local network | never: no local network, no VPN |

Never the host itself, never other applications, no open port, no device. Software that
downloads what it needs at its first start, such as the [model service](model-service.md)
loading its model, needs this way out to start at all. What the copy can reach is what
the approved application may reach anyway, so the copy adds no risk beyond it. It does
mean that the copy can do there what the application does: software that sends mail or
messages through an allowed host may send them from the copy too, while the test runs.

**Downloads it has already.** Volumes the adapter leaves out of backups (`backup: false`)
hold content the software can download again, such as models. The copy gets a copy of
them from the running application, on the same host, so it does not download gigabytes
again. That needs their size once more on the host while the test runs; the copy stops
before less than 10 % of the disk (at least 2 GB) would stay free, and then the test fails
with nothing changed. A volume the application does not have stays empty, and the new
version downloads what it needs. The copy writes only to its own copy; everything of it
is removed afterwards: containers, outbound proxy, networks, secrets and volumes.

**A first start that takes long** is waited for as on installation: as long as what it
downloads needs at 1 MB/s, plus half an hour (see
[adapters](adapters.md#a-first-start-that-takes-long)). The job says how far it is.

A version that did not work is not tried again by itself. It shows under **Operations →
needs you** with the log line that says why, and you can try it again.

**A test that could not take place** says nothing about the version. When the connection
to the host that keeps the backup breaks off, OpsTend fetches the data again, for up to
10 minutes (see [backups](backups.md)). If that host stays away, nothing is changed, the
job says so, and OpsTend tries the same version again by itself, three times in all.
After the third time it waits for you: **Operations → needs you** says why, and you
start the update again under **Versions** once both hosts are up.

## Example from the lab

An adapter written by a model, Miniflux with Postgres, updated from 2.2.3 to 2.3.5: the
database migrated from schema 99 to 135 and all data stayed; sandbox test, backup and
switch took 80 seconds. Postgres 19 for the same application was stopped in the sandbox,
because it cannot read data written by Postgres 17; the running containers were never
touched.

## Autonomous updates

With **Install updates** set to *autonomous*, every offered version is **reviewed on a copy
of the data** first, and a version that passes is taken over in the maintenance window by
itself, with a report. The choice is per application; **Settings, Applications** has the
default for new ones (`GET`/`PUT /api/apps/update-default`). Three switches widen it, all
off by default: *also new major versions*, *also when it may do more* (only an
administrator, never an AI, switches this one on), and *also fixes with a marked line in
their notes*. While a node still runs an older
OpsTend, *autonomous* works as *automatic* and the review endpoints answer `409`.

**The six steps.** Each review is a document of its own (`GET /api/workloads/{id}/reviews`),
in the application's **Versions** tab:

| # | Step | Without a model | With Zorec's model |
| --- | --- | --- | --- |
| 1 | Found | the exact images, by digest | the same |
| 2 | Notes | lines marked by the keyword rules; for a newer version a marked line waits for you | the same, and the notes are read into a form: breaking changes, steps by hand, new settings, things that moved, migrations, each quoting its line; whatever it names waits for you, for a fix too |
| 3 | Function | backup, the new version on a copy, the adapter's checks, probes against the running version and the copy | plus probes Zorec chooses, and a judgement of the copy's logs |
| 4 | Security | rights compared with the running version, image scan, new findings | the same; the rules decide |
| 5 | Adapter | skipped | when step 3 failed: up to three new versions of the adapter (`<version>+zorec.<n>`), steps 3 and 4 again with each |
| 6 | Plan | the verdict by fixed rules | the same |

**The verdict** follows fixed rules, never a model alone. *Passed*: trial, checks and probes
passed, no wider rights, no new finding at *high* or above (or known exploited), no step
by hand or new required setting named. *Waits*: something needs a person (wider rights or
a major version without its switch, a step by hand, a new setting, a new finding, a model
that found errors in the logs, no trial possible). *Failed*: the trial, a check or a probe
failed and no adapted adapter fixed it.

**Keyword rules and the model add up.** The keyword rules run with or without a model. A
model can add a reason to wait, never remove one: a line the rules mark in the notes of a
newer version waits for you even when the model names nothing. The rules do not tell a step
from a fix, so a line such as "Fixed an upgrade failure of migration 127" waits too. A
fix waits for a marked line as well. That costs false alarms; with the switch *also fixes
with a marked line in their notes* such a line of a fix is only shown, and a step by hand
can be missed. Only a signed-in person switches it on, not an AI or a token; anyone who may
change the rule switches it off. The report says which choice applied. A condition
without a keyword ("set X to keep Y") is found only by a model that names it. That a
review waits because of what the model named is covered by automated tests with recorded
notes; no live run with a real model has shown it yet.

**Notes that were not read in full wait.** When a release's notes are longer than what
OpsTend keeps, or releases in between were left out, the review waits for you and names
what was not read, for a fix too. When no notes were found at all, the report says so and the
review does not wait. A model gets at most 12,000 characters of a release and 24,000 in all;
what it did not read is named, and the keyword rules still read it.

**Probes** are of fixed kinds: `http` (a GET with an expected status and text), `tcp`,
`command` (one of the adapter's own checks, never a free command), `page` (the start page
and up to ten links it names inside the application, each below 500) and `same` (the same
status and shape on the running version and the copy). At most twenty; each runs from
inside the application's own network, against the copy and, read-only, against the
running application. Redirects are not followed.

A new version may move a service from plain HTTP to HTTPS. A probe follows it only when the
old port is gone, the service has exactly one TCP port in the new version, and that port
answers over HTTPS with a certificate of the authority the service itself names (the
adapter's action `connection`). The report then names both the port and the protocol. In
any other case the probe fails and a person decides; so it does in Proxmox containers,
where OpsTend probes plain HTTP only.

**The takeover.** A passed review schedules the update job of today for the next
maintenance window. It keeps its category (fixes or newer versions); the policy approves
it because of the review, while the kill switch, budgets, cooldowns and the window still
apply. Where that category only reports, nothing is taken over. At its time the job runs
as every update: backup, the new version on a copy **again**, switch, checks, going back
on failure. A version taken back is not taken over again by itself: no new review or takeover job is made for it, and why it did not work shows with the offer. The review itself also starts in the maintenance window, since its trial backup stops the application for a moment. Under `autonomous`, an adapter update whose images are built from source is taken over like any other, with exactly the images the trial ran: nothing is built at the takeover. When one of them is gone, or the version, the application or its settings changed since the review, nothing changes and the review waits and says why. Under the other rules such a takeover builds its images again where they are missing, so it waits for a person. On the review you can
**take over now**, **move** it to a later time or **hold** it (`POST …/reviews/{review}/plan`,
operator); an administrator **approves** a review that waits (`POST …/approve`). *Update
without a trial* stays the decision of a person signed in to OpsTend.

**An adapted adapter** keeps its id and origin, uses exactly the images under review and
may name no other. The policy approves it (audit `adapter.approve`, actor `zorec`) for this
application's update only when the review passed with it. An adapter written in your
cluster then gets that version; one built into OpsTend stays as it is, the application
runs the adapted definition, and the next version from the source wins again.

### What Zorec may do

- **Read as data:** release notes, the copy's logs, the probes' answers, cut to a fixed
  length and fenced as untrusted text. Zorec has no tool during a review.
- **Answer in forms:** the notes form, a list of probes, a judgement of logs, an adapter
  draft. An item counts only where it quotes a real line or a part of one; a probe only when it fits its
  kind and the application. An answer that does not fit twice counts as none, and the step
  goes on as without a model.
- **Never:** a shell on a host, a request outside the application, a change to the running
  application, an approval of *update without a trial*, a change of its own rule.
- **Which model:** as for drafting adapters (**Settings, AI**): a model outside your
  network only with the permission to send fleet data out. One review with a model at a
  time; the report names the model only when the review used at least one of its answers.

**Notifications** tell when an update waits for you, was taken over or was taken back
(naming what a version may do more), and, if you switch it on, when one is scheduled
([notifications](notifications.md)). AI programs can list and read reviews and prepare one
(`list_update_reviews`, `get_update_review`, `prepare_update_review`); a person starts it.

## Limits today

- The application is unavailable between step 3 and the end of step 4.
- The checks and probes decide. A new version that answers but misbehaves where no probe
  looks is not noticed.
- Steps a vendor wants done by hand between versions are not carried out by OpsTend: read
  the release notes under **Versions** before newer and major versions. Under *autonomous*
  a review that finds such a step waits for you.
- Release notes cover public repositories on GitHub, GitLab.com and Codeberg.
  Changelogs need Markdown version headings. Advisory matching still requires an exact
  running version.
- Images are found by their registry tags; software without version tags only gets
  rebuilds.
