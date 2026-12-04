# Application updates

OpsTend looks twice a day for newer versions of the images each application runs (or
when you press **Look for new versions** on its page) and installs them safely.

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

## How an update runs

1. The application is [backed up](backups.md).
2. The new version starts **in a sealed sandbox on a copy of that data** and must pass
   the application's checks and stay up. A database migration that fails, fails here.
   The running application is not touched.
3. One more backup, after which the application stays stopped, so nothing is written
   in between.
4. The new version starts and is checked again.
5. If that fails, OpsTend puts back that last backup and **exactly the images that ran
   before**, identified by digest, not by whatever their tags point to by then.

A version that did not work is not tried again by itself. It shows under **Operations →
needs you** with the log line that says why, and you can try it again.

## Example from the lab

An adapter written by a model, Miniflux with Postgres, updated from 2.2.3 to 2.3.5: the
database migrated from schema 99 to 135 and all data stayed; sandbox test, backup and
switch took 80 seconds. Postgres 19 for the same application was stopped in the sandbox,
because it cannot read data written by Postgres 17; the running containers were never
touched.

## Limits today

- The application is unavailable between step 3 and the end of step 4.
- The checks decide. A new version that answers but misbehaves is not noticed.
- Steps a vendor wants done by hand between versions are not known to OpsTend: read the
  release notes before newer and major versions.
- Release notes and security advisories of applications are not read yet.
- Images are found by their registry tags; software without version tags only gets
  rebuilds.
