# Identity, names, certificates, time

## 1. Purpose

One person has one identifier and signs in once for OpsTend, applications, VPN and servers.
People live in FreeIPA, sign-in in authentik; both sit behind contracts.
Failure of either gives nobody more rights.

## 2. Objects

Module `identity`.

| Kind | Desired | Status | Lifetime |
| --- | --- | --- | --- |
| `Person` | `username`, `display_name`, `mail`, `language`, `state: active / locked`, `expires`, `source`, `source_id`, `decoy` | `setup: sent / done / expired`, `second_factor`, `remaining_sessions[]`, `last_sign_in` | the name is reused after 90 days at the earliest; `id` never |
| `Group` | `name`, `members[]`, `managed_by: opstend / source / rule`, `role?{role, scope}`, `server_access[]{servers, login, sudo, key_required}` | `member_count`, `large` | until removed |
| `AppAccess` | `target` (`Application` or `Service`), `group`, `app_role`, `until` | `applied: Observation<bool>`, `via: oidc / saml / ldap / gateway` | until removed |
| `DnsZone` | `kind: fleet / public`, `name`, `writer: directory / control_plane / provider` | `records[]{name, type, value, mark}`, `manual[]`, `serial`, `expires_at` | until removed |
| `Certificate` | `names[]`, `for` (gateway, service, control plane, directory), `issuer` | `serial`, `not_after`, `seen_outside`, `key_ref`, `own` | until the last user is gone |

**One identifier.** `Person.id` is the identifier in the source at first import and never changes: subject for applications, entity in OpenBao, actor in every receipt. When the source is exchanged, only `source_id` changes. The username never changes.

**Roles.** `admin`, `operator`, `viewer`, `user` (only "My applications"); scope is the fleet, a site or an application group. Further right: `ai` (use models). Without a group that carries a role there is no entry.

**Emergency account.** Exactly one, not a `Person`, with a fixed subject. Password, by address, without directory, sign-in service and OpenBao. It cannot be deleted or demoted. Its password is stored as an Argon2id digest that names its parameters.

**Sessions** also survive a restart. Only their digest is stored, never in a backup.

## 3. Ports

### 3.1 `directory/v1` (FreeIPA; other directories read-only)

| Function | Input → output | Errors |
| --- | --- | --- |
| `capability` | – → write people, groups, server access, hosts, zones, certificates: `Can` | `unavailable` |
| `people`, `groups` | `since?` → list, `complete: bool` | `unavailable`, `timeout` |
| `ensure_person`, `lock_person`, `remove_person` | `Person` → `source_id` | `conflict/name_taken`, `denied`, `unavailable` |
| `ensure_group`, `set_members` | `Group` → `Receipt` | as above |
| `ensure_host`, `remove_host` | `node, ssh_host_keys[]` → one-time enrolment password as `Secret` | as above |
| `ensure_server_access` | `group, servers` → `Receipt`; login only, never a `sudo` rule | as above |
| `ensure_reader`, `ensure_manager` | `application` → account for LDAPS as `SecretRef` | as above |
| `sessions(person)` | → tickets and sessions known here | `unsupported` |
| `backup(kind: data / full)` | → stream | `busy`, `failed` |

### 3.2 `signin/v1` (authentik)

| Function | Input → output | Errors |
| --- | --- | --- |
| `ensure_client`, `remove_client` | `service, redirect_uris[], kind: oidc / saml` → `SecretRef` | `unavailable`, `invalid`, `conflict` |
| `ensure_guard`, `remove_guard` | `publication, groups[]` → check address for the gateway | as above |
| `setup_link` | `person` → link as `Secret`, 24 h, once | as above |
| `factors(person)`, `reset_factors` | → kinds and dates, never values | `not_found` |
| `end_sessions(person)` | → `ended[], remaining[]` | `unavailable` |
| `sync_now` | → `Receipt` | `busy` |
| `ensure_guest` | `name, mail, expires` → `Person` | `invalid`, `conflict` |

A **guest** is a `Person` with `source: guest`: only in authentik, always with an end.

OpsTend itself is an ordinary OIDC client (PKCE S256, `state`, `nonce`; signature RSA, ECDSA or EdDSA, never HMAC or `none`).

### 3.3 `names/v1`, `certs/v1`, `time/v1`

| Function | Input → output | Errors |
| --- | --- | --- |
| `Names::read_zone` | `zone` → records with marks | `unavailable` |
| `Names::ensure_record`, `remove_record` | `name, type, value, mark` → `Receipt` | `conflict/owned_elsewhere`, `denied`, `unavailable` |
| `Names::check` | `name, from` → `Observation<answer>` | `timeout` |
| `Certs::obtain` | `names[], for, issuer` → `Certificate` with `key_ref` in OpenBao | `rejected/challenge`, `busy/rate_limited`, `unavailable` |
| `Certs::revoke` | `Certificate` → `Receipt` | `unavailable` |
| `Time::status` | `node` → `Observation{offset, sources, authenticated}`, from the agent's port `Time` | `unavailable` |

### 3.4 What the area offers

`authorize(actor, action, target) → allow | deny{reason} | step_up` · `rights(session) → set` · `person_of(subject)` · `access_of(target) → AppAccess[]` · `may_enter(person, service)` · `preview(AppAccess change)` · `ensure_login(application)` · `lock(person)`.
Events: `identity.person.locked`, `identity.access.changed`, `identity.source.silent`, `identity.membership.foreign`.

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Create person | `read_first` | setup link shown | lock, later remove |
| Lock person | `safe` | none | unlock; sessions do not return |
| Enrol node | `read_first` | host entry confirmed by the node | un-enrol |
| Root and password SSH off | `safe` | all three ways proven and confirmed | timer on the node |
| Exchange the source of people | `read_first` | sign-in with the new source proven | old source stays 30 days |
| Renew certificate | `read_first` | gateway serves the new one | old one until expiry |

### 4.1 Set-up

Directory and sign-in belong to every setup. FreeIPA runs in a container, or by choice in a VM (2 cores, 6 GiB, 32 GiB disk) without vote and applications. authentik runs in its own machine, apart from the outer gateway and OpenBao; without virtualisation in its own container, with a note.
If the hardware is too small, the preview offers another server, an existing directory (a person confirms the fingerprint of its CA), or "later". Until then only the emergency account exists.

### 4.2 Create and lock

**Create** is one order: account in FreeIPA → synchronisation → setup link → groups, and with them applications, VPN and servers → entity in OpenBao → password safe through single sign-on. Only the setup link can bind the first passkey.

**Lock** works everywhere within 5 minutes: FreeIPA → authentik sessions → OpsTend sessions and tokens → VPN peers → OpenBao → applications → server logins, including running sessions. The result lists remaining sessions and the secrets this person saw, to rotate. Nodes also get the lock directly from the control plane.
An expiry date locks, but never the last administrator. Orders this person approved: [kernel.md](kernel.md) 2.3.

### 4.3 Sign-in of an application

In this order, as the package allows: OIDC → SAML → LDAPS with a read account → guard at the gateway. With `required_services: enforce` it does not start without.
An application that needs the directory gets a reading account, or with consent of a person a managing one limited to its own group and, if it enrols servers, to entries of servers about to join. Both reach only LDAPS, are tested every 10 minutes and replaced every 60 days.
Sensitive actions need a sign-in of the last 10 minutes (`step_up`); serious ones a passkey over the exact order.

If authentik is silent, open sessions last until their end; then only the emergency account helps.

### 4.4 Emergency account

It may see everything and do what is `light` or `noticeable`. For `serious` (assumption A7), a person registers a new passkey with the code at a server's terminal; when it may sign: [ledger.md](ledger.md) 2. No page takes the code, except the first one of an empty installation ([recovery.md](recovery.md) 1).
TOTP with ten one-time codes is selectable. Failed attempts are slowed per address. `root` on a controller can reset both; this is reported.

### 4.5 Server sign-in

| Node | `directory_client` | Accounts come from |
| --- | --- | --- |
| Debian, Ubuntu, Red Hat family, SUSE, Proxmox | `sssd` | FreeIPA |
| Alpine, Arch, outer rented servers, sites without a reachable directory | `copy` | the agent, from ledger entries `account`; a lock takes them away |
| "Off" per server | `none` | only the two local accounts |

**Enrol:** host entry with one-time password → agent runs the client, never renames the host → a ticket and a test login are read back → access rules. The rule `allow_all` goes off only after the access of every present person was tested. Enrolling again or leaving is `serious`.

**sudo.** Membership in the FreeIPA group gives the login. `sudo` needs a ledger entry `account`: person, server group, SSH key, uid, primary group, home folder, shell. A passkey confirms it in the same click that adds the person to the group. FreeIPA controls nothing else on a server:

| Way | Closed by |
| --- | --- |
| `sudo` rules and options | only files of the agent (`sudoers: files`); the same for `subid` and `automount` |
| numbers and names of groups | SSSD accepts only the fleet's number range (entry `site`), which no local account uses; it hides groups named like local ones; no merging of groups |
| uid, home folder, shell of a `sudo` person | local entries made from the ledger come before SSSD |
| a second person with the same uid | refused at every sign-in |
| key, password, Kerberos | these people sign in by SSH only with the confirmed key |
| `su`, polkit | only `root` may |

At every `sudo` the agent checks (`may_sudo`): person and server group are in the ledger and not locked, and the session was opened with the confirmed key, as told by `sshd`, never by the person's environment (unproven). The check stands in the PAM step `account`; `auth` asks the directory password.
With `key_required: false` a group is relaxed: whoever controls FreeIPA can then become root there, and the page says so.

**Two local accounts** per server, created by the agent before it joins the directory:

| | `ops-admin` | `ops-read` |
| --- | --- | --- |
| Rights | `sudo`, with an own PAM service that does not need the agent | read logs and states |
| Access | own key and random password per server, made on the server | same |
| Kept | sealed record in the core vault, opened only with the paper code | sealed record, opened with a passkey |
| After use | reported, replaced by an order | same |

The record also holds address and host key. Both accounts are tested every half year. Root and password sign-in by SSH go off, with a timer, only when both and one person have signed in.

SSH host keys stand in `Node`, FreeIPA and `opstend ssh`.

**Algorithms.** SSH key exchange only `mlkem768x25519-sha256`; relaxing per group. Account keys ECDSA P-384; `ssh-mldsa87-p384` once the distribution's OpenSSH has it: add, test, remove the old one, and back without losing access.

### 4.6 Names

- The fleet zone is `home.arpa` or a subdomain of an own domain. FreeIPA serves it and only OpsTend writes; manual entries are shown and kept. Without our FreeIPA the control plane writes it.
- `<app>.svc.<zone>`, `<service>--<app>.svc.<zone>`, `<node>.node.<zone>`, `<site>.site.<zone>`. Umlauts are written out.
- A name service runs on one or two nodes per site under a floating address. Its copy of the zone is valid for 60 days; an expired one is still answered and reported.
- With one server the router stays the name service; with two, OpsTend offers to enter both in DHCP.
- Nodes and applications can ask only this name service.
- Public zones go through a DNS provider driver; without one, the order waits with the record to create.

### 4.7 Certificates

| For | Issuer | Key | Lifetime |
| --- | --- | --- | --- |
| Public names | ACME, or an own ACME address | ECDSA P-384 | renewal after two thirds |
| Inner names and services | FreeIPA; without it OpenBao with a web CA limited to the fleet zone | ECDSA P-384 | 90 days |
| Nodes, TLS | the node key signs the link key ([agent.md](agent.md)); the ledger entry `node` vouches for the node key | ML-DSA-65 (unproven) | 90 days, renewal on day 60 |
| Nodes at OpenBao | client CA of the control plane, named in the ledger, valid only there | ECDSA P-384 | one day |
| Own certificates | person | as given | never replaced by OpsTend |

The CA for inner names carries critical name constraints (at FreeIPA unproven): [options.md](options.md) 8.

If the TLS library cannot use ML-DSA certificates, the link key is ECDSA P-384, and both sides check in `hello` the ML-DSA-65 signature of the node key over it.
The control plane fetches public certificates for all gateways, one per gateway and name. Keys are stored in OpenBao and delivered only to the node of that gateway. The outer gateway answers the HTTP challenge; the DNS challenge needs a provider driver.
Findings: 21 days before expiry without renewal, 180 days before the end of a CA, and another certificate seen from outside. Home devices need the inner CA only where no DNS challenge gives a public certificate; the signing name ([net.md](net.md) 4.2) works with either.

### 4.8 Time

Every node runs chrony against at least two sources that do not run on the fleet, such as the router and a public NTS server; they stand in the ledger entry `site`. FreeIPA is an additional source. From 1 s deviation: finding. From 10 s: the node may not lead, sign or issue. The last trusted time is stored as a lower bound and raised only if two outside sources agree. Certificates are checked against the later of both.

## 5. Invariants

| # | Statement |
| --- | --- |
| IDN-1 | `Person.id` never changes and is never given again. |
| IDN-2 (security) | Nothing FreeIPA delivers (membership, rule, number, name, home folder, shell) gives root, unless the server group is relaxed. |
| IDN-3 (security) | Resetting a password or passkey in FreeIPA or authentik gives no root where `key_required` holds. |
| IDN-4 (security) | No role comes from a claim alone: OpsTend must know the group with this role. |
| IDN-5 (security) | A lock takes effect everywhere reachable within 5 minutes, and the rest is listed. |
| IDN-6 | There is always one administrator and the emergency account. |
| IDN-7 | A silent directory changes nothing; an incomplete list never removes a person. |
| IDN-8 | Root sign-in is never off before both local accounts and one person are proven. |
| IDN-9 (security) | The key of a certificate is on its gateway and in OpenBao, nowhere else. |
| IDN-10 (security) | A token never has more rights than its person has now. |
| IDN-11 | DNS records without our mark are never changed. |
| IDN-12 | Names of applications resolve at their site while control plane and directory are off. |
| IDN-13 (security) | A membership added past OpsTend is reported and gives no role in OpsTend until confirmed. |
| IDN-14 (security) | No secret of a person passes through an order, a log or a model. |
| IDN-15 (security) | On one server, no two names share a uid. |
| IDN-16 | `ops-admin` gets `sudo` while the agent is stopped. |
| IDN-17 | After a cold start the lower bound of time rises while no application runs. |
| IDN-18 | A session survives an update of the control plane, and no backup contains one. |
| IDN-19 (security) | No client accepts a certificate of the inner CA for a name outside its limits. |
| IDN-20 (security) | A guest has no role and no access to a server. |

## 6. Patterns

P1, P2, P3, P5, P7, P8, P13, P16, P17. One suite per port: FreeIPA, a foreign LDAP directory, and a fake.

## 7. Test cases

| Level | Case |
| --- | --- |
| 2 | rights table: every role, scope, token and lock, in random order |
| 3 | create, lock, enrol, certificate renewal stopped at every step |
| 5 | FreeIPA: missing object answers "no permission"; authentik silent for two minutes at first start; synchronisation must be triggered; guest after its end; managing account changes another server; public name signed by the inner CA |
| 7 | person with and without `sudo` on Debian, Red Hat family, Proxmox and with `copy` on Alpine; root SSH off with a failed proof comes back |
| 8 | FreeIPA off, OpenBao off, both off: sign-in with both local accounts and the cached person; cold start with an expired zone copy and one time source |
| 9 | create a person on a phone; first passkey |
| 10 | FreeIPA taken over: new person, password reset, own membership, changed SSH key, `sudo` rule with `!authenticate` and `!pam_acct_mgmt`, group with the number of `disk` or the name `wheel`, uid, home folder or shell of a `sudo` person; each by SSH, `su`, console, Kerberos, polkit: no root |
| 10 | stolen authentik: reaches applications, but no serious order |
| 10 | locked person with an open SSH session, browser session, VPN and token |
| 12 | Zorec explains rights and never sees the setup link |
| 13 | built-in errors: lock skips one place, `sudo` check ignores the key, `sudoers` reads SSSD, expired zone copy not answered |

## 8. Phase

| Phase | Content |
| --- | --- |
| N1 | emergency account, `authorize`, two local accounts, client CA, time check, one certificate for the control plane |
| N2 | name service copy, host keys, lower bound of time |
| N4 | all ports, FreeIPA, authentik, people, groups, `AppAccess`, DNS, certificates, server sign-in |
| N5 | ledger entries `account` enforced; decoy account; findings on rights |
| N6 | pages, portal "My applications", Zorec |
| N8 | local accounts of 1.x move into the directory one by one, API tokens with them; the old account stays off for 30 days. Their scrypt digests are accepted until the next sign-in |
| N9 | SCIM 2.0 as a further way to take over people |

Until N5, `sudo` for directory people needs the passkey, and the word of the control plane counts.

## 9. Limits

- Whoever controls authentik can enter applications as any person.
- The table in 4.5 and the binding to the SSH session are (unproven); until the attack test passes, a server group counts as relaxed and says so.
- At the console only `ops-admin` becomes root.
- `Person.id` as subject in authentik is (unproven).
- Sessions of an application that ignores the end signal last until they expire.
- FreeIPA signs classically.
