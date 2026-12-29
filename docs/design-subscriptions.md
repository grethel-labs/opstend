# Design: subscription credentials

Status: approved by the owner on 2026-12-21. Nothing of this is built yet.
Mockup: board *Abos* on the design canvas of the applications shop.
Builds on [settings and secrets of an application in one place](design-app-config.md).

## Why

A household has accounts with Spotify, Netflix, Crunchyroll, Google, Amazon and many
more, and several applications of the fleet can use them: a media server, a music
player, a download helper, a dashboard. Today each application asks for the same user
name and password again, and each keeps its own copy. When the password changes, every
copy is wrong.

Some of these accounts belong to the household, some to one person. People keep them
in their password manager already. The owner wants one page that rules these
credentials, with the known services set up in advance, and a lookup that asks
Vaultwarden first and OpenBao when Vaultwarden has nothing.

## Goals

1. **One page, *Subscriptions***, with the common services prepared by category: what
   the household has, what each person has, which application uses what.
2. **Enter once, use in many applications.** An adapter says "this setting is the
   Spotify password"; OpsTend fills it.
3. **For the household and per person.** The lookup for a person's application goes:
   that person's collection in Vaultwarden, then the household's collection, then
   OpenBao.
4. **Vaultwarden first.** A password changed in the password manager reaches the
   applications by itself.
5. **Works without Vaultwarden**: with OpenBao alone the page is the place to enter the
   credentials.
6. **OpsTend sees only what it is given.** Never a person's whole vault.

## Non-goals

- Signing people in to the services, paying for them or checking that a subscription is
  active. OpsTend keeps and passes on credentials; what an application does with them
  is that application's matter and the terms of the service.
- A password manager in OpsTend. Vaultwarden stays the place where people keep theirs.
- Sharing a person's credentials with other people. That is what Vaultwarden's
  collections are for.
- OAuth sign-in flows per service (device codes, refresh tokens made by OpsTend). A
  token a person got elsewhere can be kept as a field; getting it is not built here.

## Anti-goals

- OpsTend holding a person's master password, or reading anything outside the
  collections shared with its own account.
- A value of a subscription in a job, a log, Zorec's context or an answer of the API
  other than a recorded *Reveal* by its owner.
- An administrator reading a person's credentials through OpsTend.
- An application that stops working because Vaultwarden is down: the value it runs with
  stays until a newer one was read.
- Brand logos of the services shipped with OpsTend.

## Constraints

- Vaultwarden encrypts on the client. OpsTend can read only what is shared with an
  account of its own, through an organisation and its collections, and it needs a
  client that speaks Bitwarden's protocol.
- Vaultwarden's sign-in through the Directory maps no groups to collections (adapter
  note of `vaultwarden` 1.1.0). Who gets which collection is set in the organisation.
- A person is a Directory person (`directory_name` of an OpsTend account signed in
  through the identity service), as with [personal AI keys](design-ai-api-keys.md).
  Local OpsTend accounts have no personal subscriptions.
- Nodes read the secrets of their applications from OpenBao at build-up, so a value an
  application uses has to be in OpenBao under that application, whatever its source.
- Services of the fleet run in their own containers; OpsTend talks to them through a
  documented interface and builds no twin of them.
- Changing what a running application receives goes through a job with a trial on a
  copy, like every change of settings.

## Approaches considered

How OpsTend reads from Vaultwarden:

1. **An account of OpsTend's own in an organisation, read through Bitwarden's
   command-line client in a sealed container beside Vaultwarden, one short run per
   sync** (chosen). People share by putting an entry into a collection; OpsTend sees
   exactly those collections; the client is the one Bitwarden maintains.

   The first draft ran the client as a standing service (`bw serve`, the Vault Management
   API). The proof showed that this service has no sign-in of its own: once unlocked,
   every local user of the host and every container in its network reads all that is
   shared. A run that signs in when needed, unlocks, reads, locks and ends opens no port
   and keeps the vault unlocked for seconds; it took 2.5 to 3.6 seconds in the proof.
2. **Bitwarden's protocol built into OpsTend** (key derivation, decryption of
   organisation keys and entries). No extra container, but an undocumented protocol to
   follow in OpsTend's core, and the account's master password inside the controller.
   Rejected.
3. **Each person gives OpsTend an API key of their own vault.** OpsTend would see whole
   vaults. Rejected by the owner's decision.
4. **OpenBao only**, people copy credentials into the page. Simple, but the password
   manager and the applications drift apart again. Kept as the fallback, not as the way.

Where the list of services lives:

1. **A data file shipped with OpsTend** plus entries a household adds itself (chosen).
2. Entries only made by hand. The owner asked for the common services to be there.
3. A list fetched from the internet. A new dependency for a list that changes slowly.

## The design

### Services and categories

A **service** is an entry of the list: id, name, category, the internet domains it
signs in at, and its fields. Fields are `username` and `password` unless the entry says
otherwise (`api_key`, `client_id` and `client_secret`, `token`, `totp`, `profile`).
OpsTend ships the list in the appendix; **Add a service** makes further ones for this
fleet.

Categories: video, anime, music, audiobooks and podcasts, books and reading, sport,
live TV, games, accounts for several services, media data and APIs, other.

### Whose it is

Every entry belongs to the **household** or to one **person**.

- Household entries are set by administrators.
- A person's entries are set by that person (*My subscriptions*, like *My API keys*).
  Administrators see that an entry exists and which applications use it, never its
  value. Everyone else sees the household's entries and their own; that another person
  has an entry for a service is nobody else's business.
- The **user name counts as a value**, of a person's entry (decided 2026-12-22, #576) and
  of the household's (#888): an application holds it as a secret, and its page only says
  that it comes from the entry. One exception: a name an adapter writes into one of its
  `files` stays an ordinary setting, which only the household's entry may then fill.
- Names that an earlier version stored in the clear move among the secrets by
  themselves, once every node knows this. Nothing restarts: the application is given the
  same value. An application with a job that runs, is approved or was prepared by a
  person is left until that job is over. An offer of OpsTend's own that waits for
  approval is withdrawn (not refused) and offered again against the new record. A job
  prepared earlier that holds the name stores it as a secret when it runs, and shows it
  nowhere. Going back to an earlier version of OpsTend afterwards: applications keep
  running with their names, but that version cannot take over a newer adapter version of
  an application whose name is required until the name is entered again.

### The person agrees

An administrator may bind a person's entry, but the entry is not read until that person
agreed (#534). The value ends up with the application, and whoever has a terminal on its
host can read it there; the agreement is the step that is the person's own.

- Asked only when somebody else binds it anew. One's own entry, the household's and
  bindings that existed before this rule ask nobody.
- The server checks right before every read: installation, a change on the tab, the
  follow-up jobs and what the tab shows. Without a yes nothing is read and the
  application keeps what it has. The action is refused with a sentence saying who was
  asked; whoever asked is told the answer and does it again.
- A yes counts for one person, application (id and adapter) and service. It is forgotten
  when the application is removed or the binding leaves the person. A sandbox of an
  application is part of it: one yes covers its sandbox and its operation, and the
  question says so.
- One open question per person, application and service; after a no it is not asked
  again for seven days.
- Only the person answers, signed in to the web app (*My subscriptions*): never an API
  token, a link or an AI. Questions and answers are in the audit log, never a value.
- A yes can be taken back there (#1116). The application keeps the value it has and keeps
  running; nothing new of the entry is read, and jobs that wait with new values are
  withdrawn. Changing the setting needs a new yes, which the person can give on the same
  page at any time while the application uses the entry; others wait out the seven days. Where the application can do without
  the value, the person can also have it removed: a job that waits for approval. What an
  application already holds cannot be made unknown; to be safe, change it at its provider.
- One setting for the fleet (`subscriptions/ask-first`, on by default). Changing it is a
  job; only a signed-in person approves switching it off.

### Where OpsTend looks

For a setting bound to service S and used for person P (or for the household):

1. Vaultwarden, collection of P (skipped for the household)
2. Vaultwarden, collection *Household*
3. OpenBao, `opstend/subscriptions/people/<P>/<S>` (skipped for the household)
4. OpenBao, `opstend/subscriptions/household/<S>`

The first place that has the service wins, and the page shows which one it was. Without
Vaultwarden the lookup starts at 3. An entry counts as found only when every field the
setting needs is filled.

**Finding a service in a collection**: an entry whose address (URI) matches one of the
service's domains, as password managers match for filling in. An entry with a custom
field `opstend` set to the service's id wins over that. Several matches without such a
field: the page lists them under *Needs you* and uses none.

### Vaultwarden

- OpsTend has **one account of its own** in Vaultwarden and is a member of **one
  organisation** (name chosen at set-up, default *OpsTend*). In it: the collection
  *Household* and one collection per person, named after the Directory name.
- OpsTend's account is a **plain member that may only view** the collections shared
  with it. It creates no collections and invites nobody. The proof measured why: an
  account that may create collections is handed every entry of the organisation by
  Vaultwarden, also of collections not shared with it. OpsTend refuses to read when its
  account has any other role.
- The page leads through the set-up once and ticks off what it can check: make the
  organisation in the web vault, invite OpsTend's account as a plain member, create its
  account and confirm it, make the collection *Household* and one per person (named
  after the Directory name), give OpsTend "can view" on them and each person theirs,
  enter the account's API key and master password on the page.
- The **client** is a second service of the `vaultwarden` adapter, a sealed container
  that rests and listens on no port. For every sync OpsTend starts one run in it on the
  node of Vaultwarden: the sign-in on standard input, the answer back sealed with a key
  made for that run, over the node's existing connection. Its sign-in (API key and
  master password of OpsTend's account) lies in OpenBao under
  `opstend/services/password-manager`, which only OpsTend reads and which cannot be
  granted to a node.
- OpsTend syncs every 15 minutes and on *Sync now*. The values of a sync live only in the
  memory of the leading node. In its state it keeps **metadata** (which service, which
  collection, which fields are filled, when changed), never values.
- Vaultwarden out of reach is not "nothing found": the lookup stops and says so, and
  the applications keep the values they have. The same holds while the account sees no
  collection *Household* (Vaultwarden takes a member's collections away when the role
  changes).
- A person's collection that was read before and is now gone, or there twice, is not a
  removed entry: what was read from it stays noted, the lookup waits for it (no fall
  back to the household or OpenBao), no job is made, and the page says so under *Needs
  you* until the collection is back or an administrator says it was removed on purpose.
- The read made at connecting is the first one: what it finds is followed in the same
  job, and the next sync reports only what changed since.

### From the lookup to the application

- At installation and on the application's tab *Settings and secrets*, a setting bound
  to a service shows **Use the subscription** with *Household* or a person to choose,
  and where the value was found. *Type it instead* stays possible.
- The value found is stored like every secret of the application
  (`opstend/apps/<application>/`), marked with its source, and passed on as the adapter
  says.
- When the source changes (a newer entry in Vaultwarden, another place wins, the entry
  is gone), OpsTend makes one `workload.configure` job per application that uses it:
  trial on a copy, way back, and the same approval a change of settings by a person
  would need. An entry that is gone changes nothing; the application keeps its value
  and the page says *source gone*.
- A sandbox gets no job. Once it is in operation, the next run every 15 minutes makes
  one for what it still holds differently. A job that was refused or did not succeed is
  not made again by itself before the entry changes once more; the tab says so and
  offers *Take the new value over*.
- *Used by* on the page lists the applications per service and per person.

### The first application

*Internxt WebDAV* is the first application of the catalog that takes its account from a
subscription: the service *Internxt* gives the account's address (`username`), its
password and, when the entry holds one, the key for one-time codes (`totp`). Whoever wants
to keep one factor leaves the key out of that entry; OpsTend then holds the password only
and asks nothing further. Typing all three at installation stays possible.

### The page

`/subscriptions`, in the navigation under *Care* for administrators and as *My
subscriptions* for every signed-in person.

- on top, the lookup order as three steps, with what is connected (Vaultwarden yes or
  no, last sync);
- category chips and a search field;
- one tile per service with initials, the name, *Household* / the people who have it /
  *not set*;
- a panel per service: who has it and from where, the fields (filled or not), *Used
  by*, *Set for the household* (to OpenBao), *Reveal* for the owner of the entry.

## Interfaces (contract)

### The list of services

`src/opstend/catalog/subscriptions/services.yaml` (a folder of its own: the YAML files
directly in `catalog/` are adapters):

```yaml
- id: spotify
  name: Spotify
  category: music
  domains: [spotify.com]
  fields: [username, password]          # the default, may be left out
- id: tmdb
  name: The Movie Database (TMDB)
  category: media-data
  domains: [themoviedb.org]
  fields: [api_key]
```

Ids are lower case with dashes and never change. A fleet's own services live in the
replicated state (kind `subscription_service`) in the same shape.

### Adapter key `subscription` on a setting

```yaml
settings:
  - name: spotify_user
    label: Spotify user name
    type: string
    env: SPOTIFY_USERNAME
    subscription: {service: spotify, field: username}
  - name: spotify_password
    label: Spotify password
    type: secret
    env: SPOTIFY_PASSWORD
    subscription: {service: spotify, field: password}
```

- `service` is an id of the list; an unknown id is an error when the adapter is read.
- `field` is one of the service's fields. Fields other than `username` make the setting
  a secret whatever its `type` says.
- All settings of one application bound to the same service are always taken from the
  same entry.
- Node feature `adapter-setting-subscription`; an adapter with the key is held back
  until every node has it.

### Slot and client

- New slot `password-manager`, provided by the `vaultwarden` adapter from the version
  that brings the client as its second service. `uses` does not offer it to
  applications.
- The image of the client is built in a repository of its own,
  `grethel-labs/vault-client` (Bitwarden's command-line client with a fixed checksum
  and one script), tested against a real Vaultwarden; an adapter version names one
  pair of Vaultwarden and client that was tested together.
- One run: standard input `{"format": 1, "client_id", "client_secret", "password",
  "organisation", "key"}`, one line of output, `{"format": 1, "sealed": "…"}` (the
  organisations, collections and entries, sealed with `key`) or
  `{"format": 1, "error": "sign_in_failed" | "wrong_password" | "rate_limited" |
  "unreachable"}`. Nothing else is printed or logged. `key` is 32 random bytes of
  that run (base64); `sealed` is base64 of a 12-byte nonce and the AES-256-GCM text,
  bound to the words `opstend-vault-read/1`. An account with the wrong role is not an
  error of the run: it answers the organisations with the account's role and state and
  no collection or entry, and OpsTend's module makes the state `wrong_role` of it.
- In OpsTend the module `opstend.subscriptions.vault` gives the lookup `find(collection,
  service)`, `status()` and `sync()`. Matching a service to an entry (custom field
  `opstend`, else the base domain of its address) is done in OpsTend, on entries of the
  configured organisation and the named collection only. A person is matched to a
  collection by its name.

### OpenBao

```
opstend/subscriptions/household/<service>          fields as keys
opstend/subscriptions/people/<person>/<service>    fields as keys
opstend/services/password-manager                  sign-in of OpsTend's account
```

Nodes get no access to `opstend/subscriptions/`; only OpsTend reads it.

### API

| Call | Who | What |
| --- | --- | --- |
| `GET /api/subscriptions` | viewer | services with category, fields, who has it (`household`, people), `found_in` per holder, `used_by`; no values. People as holders (and what uses their entries) only for an administrator; anyone else gets the household and themselves, with `mine` set on their own |
| `GET /api/subscriptions/mine` | signed-in person | the same for that person only |
| `PUT /api/subscriptions/household/{service}` | administrator | set fields in OpenBao |
| `PUT /api/subscriptions/mine/{service}` | the person | set own fields in OpenBao |
| `DELETE …/household/{service}`, `…/mine/{service}` | as above | remove the OpenBao entry |
| `POST …/household/{service}/reveal`, `…/mine/{service}/reveal` | administrator for the household, the person for their own; web app only | one field, recorded |
| `POST /api/subscriptions/services` | administrator | add a service of the fleet's own |
| `GET /api/subscriptions/vault` | administrator | state of the connection, organisation, collections, last sync, *needs you* |
| `PUT /api/subscriptions/vault` | administrator | connect or disconnect Vaultwarden (a job) |
| `POST /api/subscriptions/vault/lost/{collection}/confirm` | administrator, web app only | a collection that is gone was removed on purpose |
| `POST /api/subscriptions/sync` | operator | sync with the password manager now |
| `POST /api/subscriptions/follow/{id}` | operator | ask for the job that takes an application's changed values over |

`POST /api/workloads` and `POST /api/workloads/{id}/settings` take
`subscriptions: {"<service>": "household" | "person:<name>" | "typed"}`.

In `GET /api/workloads/{id}/config` an item carries
`subscription: {service, field, bound_to, found_in}` with `found_in` one of
`vault-person`, `vault-household`, `openbao-person`, `openbao-household`, `typed`,
`nowhere`, `gone`. While OpenBao or the password manager cannot be read the row says
which of the two it waits for, not `nowhere`.

### Zorec and AI programs

The tools are in [mcp.md](mcp.md#subscriptions). No value goes through a model. A model
never has an administrator's rights in a binding, and binds no person's entry itself:
text it read could make it do that, and a policy approve the job. The person presses a
button, which names whose entry goes into which application; so does the job.
"Removed on purpose" (`lost/confirm`) has no tool.

### Whose entries a name holds

A person's entries, AI keys and approvals lie under their user name at the identity
provider. The OpsTend account is the provider's issuer and subject. They stay with the
sign-in they were made with (`opstend.person_binding`):

- With one provider and unchanged accounts nothing is to be done: the account that made
  what a name holds is its account, also right after an update.
- A sign-in that carries the name otherwise, or a name whose data comes from several
  sign-ins, gets nothing of it and is told why. Applications keep what they have.
- An administrator hands a name over under Settings, Accounts, and says whether the same
  person made what it holds (kept) or somebody else (entries thrown away unread, keys
  revoked, approvals withdrawn). An answer to "may this application use your entry" is
  the answering account's, and the question goes only to the account that has the name.
  With the fleet's recovery code it counts at once; without it after 72 hours, in which
  the account that has the name can decline. The wait is no setting.
- authentik's subject (its default, a hash of the user's number and the installation)
  stays when authentik is restored from a backup, and is new when authentik is set up
  anew: then the names are handed over once, all together.
- A no holds for seven days: no handover of that name is asked again before that, to
  whichever account (the recovery code still works).
- The rule counts once every controller knows it; until then a difference is recorded.
  Once it has counted it stays so.

This does not protect against root on a controller, against an administrator of the
provider who resets the password of the same account, against who has a terminal on an
application's host (they see what that application was given), against who controls
OpsTend's updates, or against a recovery code in the wrong hands. Who controls the
address and certificate of the provider in use can issue the same subject. The warning
during the 72 hours is only as good as its way: who switches notifications off or sends
them elsewhere takes it from the person, and who has already changed the provider also
takes from them the sign-in to decline with (a session that is still open can).

### Order

1. **Proof first**: on a throwaway machine, OpsTend's account reads an entry of a shared
   collection of a real Vaultwarden through Bitwarden's client, and nothing outside it.
   Done on 2026-12-21 with Vaultwarden 1.37.5 and client 2026.11.2; what it changed is
   marked in this document.
2. The list, the OpenBao side, the page (works without Vaultwarden).
3. The adapter key and the binding on the application's tab.
4. The client, the set-up, the sync and the jobs on a change.

## Decided by the owner

- A page of its own for subscription credentials, with categories and the common
  streaming services set up in advance (2026-12-20).
- For the household **and** per person; Vaultwarden is asked first, OpenBao next.
- OpsTend gets its own account in a Vaultwarden organisation with a collection for the
  household and one per person; it never sees a person's whole vault.
- It works with OpenBao alone.
- OpsTend's account in Vaultwarden only reads; a person makes the organisation and the
  collections (2026-12-21, after the proof). A second, selectable way in which OpsTend
  manages the collections of an organisation of its own is kept as issue #508 and not
  built.
- The image of the client gets a repository of its own, `grethel-labs/vault-client`
  (2026-12-21).

## My calls (correct me)

- Bitwarden's own client in a container, not the protocol in OpsTend's core; one run
  per sync instead of a standing service, and its answer sealed for that run.
- Within OpenBao the person's entry comes before the household's.
- A service is found in a collection by its address; a custom field `opstend` decides
  when that is not enough. Nobody has to rename entries.
- The value an application uses is copied into its own secrets in OpenBao. Otherwise
  nodes could not start applications while Vaultwarden is down.
- A changed password makes a job with the usual trial and approval, not a silent change.
- An administrator cannot reveal a person's entry through OpsTend.
- Sync every 15 minutes and on request.
- Initials on the tiles, no logos.
- Beside streaming, the list has **accounts for several services** (Google, Apple,
  Amazon, Microsoft) and **media data and APIs** (TMDB, Trakt, OpenSubtitles and the
  like), because media applications ask for exactly those.
- Regional services are included for the German-speaking countries and the larger
  European and international markets; the list is long, not complete, and a missing
  service is one click to add.

## Left to the builder

- How OpsTend's account comes to be when Vaultwarden only lets people sign in through
  the Directory.
- The matching of addresses to domains (base domain, as Bitwarden's default).
- Paging and search of the list.

## Appendix: the services shipped

Ids are the names in lower case with dashes unless given.

**Video** — Netflix, Amazon Prime Video (`prime-video`), Disney+ (`disney-plus`),
Apple TV+ (`apple-tv-plus`), Max (HBO), Paramount+, Peacock, Hulu, YouTube Premium
(`youtube`), discovery+, SkyShowtime, WOW / Sky (`sky`), RTL+, Joyn, Rakuten TV, MUBI,
Canal+, Viaplay, Videoland, Movistar Plus+, Atresplayer, Filmin, Mediaset Infinity,
BritBox, Acorn TV, ITVX, Channel 4, BBC iPlayer, Stan, Binge, Crave, JioHotstar, ZEE5,
SonyLIV, Viu, iQIYI, WeTV, U-NEXT, ABEMA, Globoplay, Shahid, Starz, AMC+, Shudder,
Criterion Channel, Curiosity Stream, Nebula, Dropout, Tubi, Pluto TV, Plex, Kanopy,
Hoopla, Vimeo, Twitch, Kick.

**Public broadcasters** (category video) — ARD Mediathek, ZDF, Arte, 3sat, ORF ON, SRF
Play (Play Suisse), France.tv, RaiPlay, RTVE Play, NPO Start.

**Anime** — Crunchyroll, HIDIVE, ADN (Animation Digital Network), Aniverse, Bilibili,
RetroCrush.

**Music** — Spotify, Apple Music, YouTube Music, Amazon Music, Deezer, Tidal, Qobuz,
SoundCloud, Napster, Pandora, iHeartRadio, SiriusXM, TuneIn, Bandcamp, Mixcloud,
Beatport, Idagio, Audiomack, Anghami, JioSaavn, Gaana, KKBOX, LINE Music, NetEase Cloud
Music, QQ Music.

**Audiobooks and podcasts** — Audible, Storytel, BookBeat, Nextory, Podimo, Pocket
Casts, Libro.fm, Audioteka, Blinkist, Everand.

**Books and reading** — Kindle Unlimited, Kobo Plus, Skoobe, Readly, tolino, Onleihe,
Libby (OverDrive), Perlego.

**Sport** — DAZN, Sky Sport / WOW Sport (`sky-sport`), MagentaSport, Dyn,
Sportdeutschland.TV, Eurosport, ESPN+, NFL+, NBA League Pass, MLB.TV, NHL.TV, F1 TV,
MotoGP VideoPass, UFC Fight Pass, Tennis TV, TNT Sports, beIN Connect, FloSports, Fubo.

**Live TV** — MagentaTV, waipu.tv, Zattoo, HD+, Vodafone GigaTV, O2 TV, 1&1 TV, YouTube
TV, Sling TV, Philo, Sky Go.

**Games** — Xbox Game Pass, PlayStation Plus, Nintendo Switch Online, GeForce NOW,
Steam, Epic Games, GOG, EA Play, Ubisoft+, Battle.net, Amazon Luna, Apple Arcade,
Google Play Pass, Boosteroid, Shadow, Humble Choice.

**Accounts for several services** — Google, Apple, Amazon, Microsoft, Meta, Samsung.

**Media data and APIs** — TMDB (`api_key`), TheTVDB (`api_key`), Trakt (`client_id`,
`client_secret`), OpenSubtitles (`username`, `password`, `api_key`), fanart.tv
(`api_key`), OMDb (`api_key`), Last.fm (`api_key`, `client_secret`), ListenBrainz
(`token`), MusicBrainz, Discogs (`token`), Spotify for Developers (`client_id`,
`client_secret`), YouTube Data API (`api_key`), AniList (`client_id`, `client_secret`),
MyAnimeList (`client_id`), Kitsu, SIMKL (`client_id`, `client_secret`), IGDB
(`client_id`, `client_secret`), Google Books (`api_key`).
