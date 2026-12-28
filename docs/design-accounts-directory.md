# Design: people in the Directory, and the Directory as a required service

Status: approved by the owner on 2026-12-22. Nothing of this is built yet. Written from the code of release
1.92 and the repositories `directory` 0.4.1 and `identity` 0.3.0; nothing was tried live.
Mockup: board *Personen* (`Users.dc.html`) on the design canvas of the applications shop.
The navigation part of the same order is in
[sections of applications in the navigation](design-app-sections.md).

Lines marked **(coordinator)** are decisions the coordinating session made on
2026-12-21 so that the design could be written; the owner approved them with this
document. Lines marked **(decided 2026-12-22)** were proposals or open questions that
the owner settled with the approval.

The pages in the web app build on the coming system of interface elements (its own
design, not approved yet); building the web part starts after that.

## Why

The owner's order of 2026-12-21: make adding and managing people better, bring the
Directory to a full version, connect OpsTend's own accounts through the Directory, and
make the Directory a required internal application, as the sign-in service is meant to be.

Today a person exists in up to three places, and each has its own page:

| Place | What is kept there | Page |
| --- | --- | --- |
| OpsTend (`api/users.py`) | local accounts with a password, a second factor and a role (`admin`, `operator`, `viewer`, `ai`); one of them is the emergency account | Settings → Accounts |
| Directory (FreeIPA) | people, groups, passwords | the panel of the application `directory-panel` |
| Sign-in service (authentik, repository `identity`) | a copy of the Directory's people (LDAP source), second factors, sessions | its own interface |

OpsTend already accepts a sign-in from the sign-in service (OpenID Connect, groups give
the role, `api/identity.py`). Such an account is a copy in OpsTend (`source: oidc`) that
carries the person's Directory name. Only these accounts can hold personal AI keys and
personal subscription entries (`ai_keys.person_of`); a local account cannot.

Three more things are in the way:

- A new person can sign in only after authentik's next LDAP sync, up to two hours later
  (#416; after changes made through OpsTend it now reads at once, see
  [managed directory](managed-directory.md#changes-and-the-sign-in)).
- Nothing in the code makes the Directory or the sign-in service required. Neither is
  in the built-in catalog; their adapters live in their own repositories. Setup neither
  installs nor asks for them.
- OpsTend can set the Directory up by itself only as a VM on a Proxmox VE server
  ([design](design-directory-vm.md)). The owner's rule since 2026-12-06 is: services run
  in their own containers, a VM is the choice, not the default.

[Target architecture](target-architecture.md) already says, as decided and not built:
OpsTend signs in through an identity container, and only the emergency account stays
local. This design builds that and adds the Directory behind it.

## The owner's four conditions

The owner approved this design on 2026-12-22 with four conditions. Each is kept like
this:

1. **Easy to use.** Everyday work with people happens on one page, *People*, in plain
   words; adding a person is one form and one job, and the page says before each step
   what will happen.
2. **Uniform.** The settings of the Directory and of the sign-in service look like the
   settings of every other application: the page *Settings and secrets* of their
   section in the navigation ([sections](design-app-sections.md)). The People page is
   built from the same elements as panel pages (table, form, actions) and has no look
   of its own.
3. **One abstracted system, no special way per application.** Every setting this
   design adds (the group mapping, *Allow more local accounts*, the fallback sign-in,
   `required_services`, how long a setup link is valid) is declared as a setting in the
   one settings system ([settings and secrets of an application in one
   place](design-app-config.md)) and reaches the navigation through the one adapter key
   `panel.navigation`. Nothing here gets its own settings store or its own form.
4. **Zorec can do all of it.** Every action on a person and every setting named here
   is an action or a setting Zorec can ask for by name. It becomes a job with a preview
   that a person approves, as for anyone else; no switch exists that only a mouse
   reaches. A value shown once (setup link, start password) goes to the person who
   approved the job and never into Zorec's context.

## Goals

1. **One page, *People*.** It lists the Directory's people with what each may do in
   OpsTend, and adds, changes, locks and removes them. Nobody has to open the Directory
   panel or authentik for everyday work.
2. **One source.** A person exists once, in the Directory. Their groups there decide the
   role in OpsTend and the access to published applications.
3. **Always a way in.** The emergency account works with the Directory and the sign-in
   service down, before either exists, and after a disaster restore.
4. **Nobody is locked out by the change.** Existing installations keep working on the
   day of the update; local accounts move one at a time, by a job a person approves.
5. **The Directory and the sign-in service are required system services**: set up by
   default, watched, backed up, updated, and not removable while something depends on
   them.
6. **Directory 1.0**: a release that OpsTend can install without hand work, in a
   container by default.

## Non-goals

- A second directory product, or LDAP directories other than FreeIPA.
- SCIM. Locking takes effect through the Directory and the sign-in service, see below.
- Roles of independent applications from Directory groups (still "not built" in the
  target architecture).
- Changes to what the four roles may do.

## Anti-goals (failure even if it works)

- Someone who could sign in before the update cannot sign in after it.
- A feature of today's accounts disappears without the owner having been asked.
- The emergency account depends on anything outside OpsTend.
- A small host can no longer run OpsTend at all because it cannot carry FreeIPA.
- A secret (password, setup link, token) lands in a log, an audit entry or a job record.

## Approaches considered

**A. The Directory is the source, the sign-in service signs in (chosen, coordinator).**
The *People* page reads and changes the Directory. OpsTend's accounts are copies made at
sign-in, as `source: oidc` accounts are today. One password and one second factor for
OpsTend and every published application. It follows the decided target architecture and
reuses the OIDC sign-in, the group mapping and the panel actions that exist. The price:
signing in depends on two services, so the emergency path has to be right, and the sync
delay (#416) has to go.

**B. OpsTend checks passwords at the Directory itself (LDAP bind), without the sign-in
service.** One service less in the path. But there is no single sign-on with published
applications, the second factor would exist twice, and a second sign-in path has to be
hardened. Kept as a selectable fallback for later (below), not as the main way.

**C. Local accounts stay and only get a Directory name.** The smallest change, and
exactly the "next to it" the owner does not want: two passwords, two places to lock.

## Design

### Words

- **Person**: an entry in the Directory. Key: the Directory user name.
- **Account**: what OpsTend keeps about someone who may sign in: for a person, a copy
  (role, language, navigation choices, API tokens); for a local account, also the
  password.
- **Emergency account**: the one protected local administrator (`accounts.py`).

### Part 1: roles come from groups

- OpsTend makes four groups in the Directory with its own account: `opstend-admins`,
  `opstend-operators`, `opstend-viewers`, `opstend-ai` (names **decided 2026-12-22**). They are the default mapping of
  a new installation **(coordinator)**. The mapping stays editable (it is the existing
  setting of `identity/oidc.py`); an installation that has one keeps it.
- The highest role among a person's groups counts, as today. No group, no way in.
- The four groups carry rights. The Directory panel already refuses to change such
  groups for an operator (directory 0.3.1). OpsTend marks its four groups so that this
  rule covers them.
- A role changes at the next sign-in today. With this design OpsTend also asks the
  Directory at once after its own jobs and at least every 5 minutes (the check that
  `ai_keys` already makes for its groups), and ends the sessions of a person whose role
  dropped or who was locked.

### Part 2: the People page

The page replaces Settings → Accounts. It is OpsTend's own page, built from the same
elements as panel pages, because it joins three sources: the Directory (people, groups, lock state), OpsTend (role,
last sign-in, API tokens, local accounts) and the sign-in service (second factor,
setup pending).

| Action | Who | What happens |
| --- | --- | --- |
| Add a person | administrator | person in the Directory, groups, then a setup link (default) or a start password, shown once |
| Change name shown, e-mail, other groups | administrator; operator for groups without rights | Directory |
| Change the role in OpsTend | administrator | membership in the four groups |
| Reset the password, new setup link | administrator; operator for people without rights | Directory; shown once |
| Remove the second factor | administrator | sign-in service |
| Lock, unlock | administrator; operator for people without rights | Directory, then sessions end at once |
| Remove | administrator | Directory; OpsTend's copy, sessions and API tokens go with it |

- Every action is a job with a preview and an audit entry that names who did what to
  whom; never a value **(coordinator)**. An administrator confirms with their own
  sign-in, as today.
- OpsTend calls the Directory with its own account, through the same code the panel
  uses. The panel application stays for groups, DNS records and hosts; its people page
  stays too, so nothing is taken away.
- **A new person can sign in at once.** After each such job OpsTend asks the sign-in
  service to read the Directory now (a new action of the `identity` adapter, #416). The
  job is done only when the sign-in service knows the person. This is a condition for
  calling the part finished **(coordinator)**.
- The last administrator cannot be removed, locked or demoted: OpsTend refuses when no
  other person in an administrators' group would be left. The emergency account does
  not count for this rule, so a fleet is never run from the emergency account alone
  without saying so.
- The page says what each person may do in plain words and shows people without any
  role in OpsTend too (they may still use published applications).

### Part 3: the person's name

- The Directory user name is the key everywhere: OpsTend's copy, the audit log,
  personal AI keys, subscription entries (`person:<name>`), sign-in groups of
  publications.
- **The name cannot be changed in OpsTend.** The form says so before the person is
  made. A person who needs another name gets a new person; the page offers *Move to a
  new name* later only if the owner wants it (it would have to move subscription
  entries, keys and the copy in one job).
- A name changed in FreeIPA behind OpsTend's back: the sign-in service reports the same
  subject with another name. OpsTend then keeps the old name on its copy, refuses
  nothing, and opens a decision that says which keys and entries still carry the old
  name. Nothing is moved or deleted without a person.
- A removed person's name is not given to a new person for 90 days **(decided 2026-12-22)**, so that old
  entries and log lines cannot be mistaken for the new person's.
- Consent for subscription bindings (#534): if the owner turns that on, it asks the
  person the entry belongs to. That is the same key, so the two fit without a change
  here; removing a person ends their bindings as the subscriptions design says.

### Part 4: the emergency account and what happens when a service is down

The emergency account stays as built and tested (2026-12-06): local, marked, not
removable, with its own password and second factor, reset on a controller with
`sudo opstend emergency-reset`.

| Situation | Way in |
| --- | --- |
| First setup, before the Directory exists | setup makes the emergency account first, as today's first administrator |
| Sign-in service down | emergency account; the sign-in page says the service does not answer |
| Directory down, sign-in service up | people who have signed in before still can (the sign-in service keeps its copy); new people and password changes wait |
| Both down, node cut off | emergency account |
| After a disaster restore | emergency account (it is in OpsTend's own backup), then the Directory from its backup, then the sign-in service |

- OpsTend raises an incident when either service does not answer, and the People page
  shows it.
- The settings of this part and of part 1 (group mapping) are settings of the slot
  `identity` in the one settings system, shown on *Settings and secrets* of the section
  *People and sign-in*; a change is a job.
- **More local accounts stay possible** behind a setting *Allow more local accounts*:
  off for a new installation, on for an existing one until its local accounts have
  moved **(coordinator)**. Turning it off never removes an account; it only stops new
  ones.
- **Selectable fallback, a later building step (coordinator):** *sign in with the
  Directory password when the sign-in service does not answer* (approach B), off by
  default. It needs, before it may be offered: the bind over the pinned TLS connection
  only; the same pause after failed tries as local sign-in; OpsTend's own second factor
  for these people or a refusal for administrators without one; offered only while the
  sign-in service really fails its check; every such sign-in in the audit log and as a
  notification.

### Part 5: moving an existing installation

- The update changes no account. The People page shows local accounts in the same
  list, marked *local*, with *Move to the Directory*.
- *Move* is a job per account: make the person (same name if it fits the Directory's
  rules and is free, else the administrator chooses one), put them into the group of
  their role, hand out a setup link. The local account keeps working. When the person
  has signed in once through the sign-in service, OpsTend joins the two: language,
  navigation choices and **API tokens** move to the person's copy (a token keeps its
  key; its rights stay capped by the owner's role as today), and the local account is
  switched off, not deleted, for 30 days **(decided 2026-12-22)**.
- A local account that already has a twin among the people (same name) is offered
  *Join* instead of *Move*.
- The emergency account never moves.
- The owner's fleet signs in through the sign-in service already; its accounts are
  `source: oidc` copies and its group mapping stays. For it the change is the new page
  and the four default groups offered, not forced.

### Part 6: required system services

"Required" means, for the slots `directory` and `identity`:

1. **Setup installs them by default**, after the emergency account, OpenBao and the
   public entry or VPN, in this order: Directory, then sign-in service, then the first
   person (the one who ran setup gets a person in `opstend-admins` and a setup link).
2. **The catalog ships their adapters.** Both adapters become part of OpsTend's
   built-in catalog as followed versions of their repositories
   ([follow versions](design-follow-versions.md)), so that a fresh installation needs
   no outside catalog source.
3. **They cannot be removed while in use.** *Remove* is refused with the list of what
   depends on them; the way out is the job *Switch provider* (to an outside FreeIPA or
   OpenID Connect provider), with a preview, a check and a way back, as the target
   architecture asks for every slot.
4. **They are watched, backed up and updated like the other system services**, and the
   nightly Directory backup (`directory.backup`) is a condition for the slot being
   shown as healthy.
5. **When a host cannot carry them (decided 2026-12-22):** setup says so, with the
   numbers, and offers *Use an outside Directory* or *Later*. With *Later*, OpsTend
   runs with the emergency account and local accounts, and an open decision reminds
   until the slot is filled. The stricter reading, no installation without a Directory,
   is one setting (`required_services: enforce`), not another design: setup then stops
   at this step instead of offering *Later*.

What the pair costs, from the adapters and the Directory's own notes: FreeIPA wants at
least 4 GiB of memory (OpsTend's VM uses 6), the sign-in service about 2.4 GiB with its
database. A fleet of one small machine cannot carry that next to its applications,
which is why point 5 offers a choice instead of refusing the installation.

### Part 7: the Directory in a container by default

The decided default is a container, a VM the choice **(coordinator, from the owner's
decisions of 2026-12-06 and 2026-12-19)**. What FreeIPA in a container needs, as the
Directory project's qualified profile states it (`deploy/container.md`, support matrix):

| Need | State |
| --- | --- |
| A systemd container (`--systemd=always`), its own user namespace of 65,536 ids, a read-only root, one data volume | what OpsTend's `directory-serve` already starts inside the VM |
| Podman 5.8, cgroups v2, nftables, SELinux | qualified only on Rocky Linux 9 (aarch64); x86_64 is "pending acceptance" (directory#5), although the owner's own Directory runs that way |
| Its own address and name that never change, DNS and Kerberos ports on that address | the profile puts the address on a dedicated bridge; an application of OpsTend gets host ports today |
| Debian 13 and Proxmox VE (Podman 5.4), AppArmor instead of SELinux | not qualified (#268) |
| Alpine (no systemd on the host), openSUSE | not tried; the container brings its own systemd, so it may work, but nothing says so yet |
| Proxmox LXC as the runtime | not possible today: panels and one-off exchanges do not run there (#525), and a systemd container with its own user namespace inside an unprivileged LXC is not tried |

So the honest order is:

1. **Qualify first.** The Directory project qualifies its container on x86_64 and on
   Debian 13 with Podman 5.4 and AppArmor, and says for Alpine and openSUSE whether it
   runs. This is live work on throwaway machines and part of Directory 1.0.
2. **Then the adapter.** The Directory gets an OpsTend adapter (`provides: [directory]`)
   that runs the qualified container as a system service. It needs two things from
   OpsTend that an adapter cannot ask for today: a fixed address of its own (not host
   ports) and a systemd container. Both are small, named additions to the adapter
   format, limited to adapters that provide a slot.
3. **The VM stays a choice**, as built, and is what setup offers on a Proxmox VE server
   when the host itself is not qualified for the container.
4. Until 1 and 2 are done, "required" can only be kept on hosts where a way exists
   (container on Rocky, VM on Proxmox, or an outside FreeIPA). Setup says this instead
   of failing.

### Part 8: Directory 1.0

1.0 means **(coordinator)**: `service.yaml` says stable, and these are done and
recorded in the project's acceptance file:

- x86_64 container qualified (directory#5), and Debian 13 as in part 7.
- Recovery on a replacement host automated and tried (directory#4).
- Start password, setup link, host add and remove tried against a real FreeIPA and a
  real authentik (directory#17).
- `upgrade` built: a new FreeIPA image is taken with a backup before and a way back.
- The panel as a signed image named by digest, not built from a commit.
- The adapter of part 7, so that OpsTend installs the Directory without hand work
  (#268).
- Access rules: `allow_all` replaced by rules per host group (#394).
- The actions the People page needs, with a read-back after every change.

The sign-in service needs, for the same order: the action *read the Directory now*
(#416), the sign-in pause that a stranger cannot use to lock someone out (identity#14),
and `akadmin` with a second factor or without a password on the public sign-in
(identity#15).

## Constraints

- Jobs wait for a person as today; nothing here approves itself.
- A setup link or start password is shown once to the person who asked, and is never
  stored, logged or put into a job record.
- Nodes of an older release must keep working during a rolling update: new keys on the
  account document are data an older node writes back unchanged, as the emergency mark
  was.
- A cut-off node signs nobody in through the sign-in service; the emergency account
  works there.

## Order and testing

Each part is finished only after it ran on the real path in the lab: a fresh
installation that sets up the Directory and the sign-in service, adds a person who
signs in at once, moves a local account with an API token, locks a person and sees the
session end, then stops each service in turn and signs in with the emergency account,
and restores all three from backups on a new machine.

Building is split so that no two sessions write the same files:

| Session | Repository and files | Depends on |
| --- | --- | --- |
| U1 | opstend: `api/users.py`, `accounts.py`, `identity/`, a new people module, the move job | U4 for the sync action |
| U2 | opstend: `system_services.py`, `directory_setup.py`, `directory_vm.py`, setup, the required rule, catalog entries of the two services | U3 for the adapter |
| U3 | directory: 1.0 as in part 8 | lab machines |
| U4 | identity: sync action, identity#14, identity#15 | none |
| U5 | opstend `web/`: the People page (and the navigation of the other design) | U1's API; after the session that builds the settings tab and subscriptions pages; after the element system is approved and built |

## Decided by the owner on 2026-12-22

- A host that cannot carry the Directory and the sign-in service: they stay the
  default in setup, with *Use an outside Directory* and *Later* as choices (part 6,
  point 5).
- The four group names, 30 days for a switched-off local account, 90 days before a
  removed person's name is free again.

## Calls made by the builder

None yet.
