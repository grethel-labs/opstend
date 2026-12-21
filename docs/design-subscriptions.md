# Design: subscription credentials

Status: **draft, waits for the owner's approval**. Nothing of this is built.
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
   command-line client as a small service** (`bw serve`, the documented Vault Management
   API) in a sealed container beside Vaultwarden (chosen). People share by putting an
   entry into a collection; OpsTend sees exactly those collections; the client is the
   one Bitwarden maintains.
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
  value.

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
- The page leads through the set-up once: make the organisation in the web vault,
  invite OpsTend's account, confirm it. From then on OpsTend makes the collections and
  gives each person theirs. What Vaultwarden does not let an account do by itself stays
  a step for a person, named on the page.
- A new service **password manager bridge** runs Bitwarden's client as a local service
  in its own sealed container: it reaches Vaultwarden and nothing else, and only
  OpsTend reaches it. Its sign-in (API key and master password of OpsTend's account)
  lies in OpenBao under `opstend/services/`, which only OpsTend reads.
- OpsTend asks the bridge every 15 minutes and on *Sync now*. It keeps **metadata** in
  its state (which service, which collection, which fields are filled, when changed),
  never values.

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
- *Used by* on the page lists the applications per service and per person.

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

### Slot and bridge

- New slot `password-manager`, provided by the `vaultwarden` adapter from the version
  that brings the bridge as its second service. `uses` does not offer it to
  applications.
- OpsTend speaks the Vault Management API of the bridge (`/status`, `/sync`, `/unlock`,
  `/list/object/items?organizationId=…&collectionId=…`, `/list/object/org-collections`,
  `/object/org-collection`) over the fleet's internal network.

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
| `GET /api/subscriptions` | viewer | services with category, fields, who has it (`household`, people), `found_in` per holder, `used_by`; no values |
| `GET /api/subscriptions/mine` | signed-in person | the same for that person only |
| `PUT /api/subscriptions/household/{service}` | administrator | set fields in OpenBao |
| `PUT /api/subscriptions/mine/{service}` | the person | set own fields in OpenBao |
| `DELETE …/household/{service}`, `…/mine/{service}` | as above | remove the OpenBao entry |
| `POST …/reveal` | owner of the entry, web app only | one field, recorded |
| `POST /api/subscriptions/services` | administrator | add a service of the fleet's own |
| `GET /api/subscriptions/vault` | administrator | state of the connection, organisation, collections, last sync, *needs you* |
| `PUT /api/subscriptions/vault` | administrator | connect or disconnect Vaultwarden (a job) |
| `POST /api/subscriptions/sync` | operator | ask the bridge now |

`POST /api/workloads` and `POST /api/workloads/{id}/settings` take
`subscriptions: {"<service>": "household" | "person:<name>" | "typed"}`.

In `GET /api/workloads/{id}/config` an item carries
`subscription: {service, field, bound_to, found_in}` with `found_in` one of
`vault-person`, `vault-household`, `openbao-person`, `openbao-household`, `typed`,
`nowhere`, `gone`.

### Order

1. **Proof first**: on a throwaway machine, OpsTend's account reads an entry of a shared
   collection of a real Vaultwarden through the bridge, and nothing outside it. Without
   this proof nothing else is built on Vaultwarden.
2. The list, the OpenBao side, the page (works without Vaultwarden).
3. The adapter key and the binding on the application's tab.
4. The bridge, the set-up, the sync and the jobs on a change.

## Decided by the owner

- A page of its own for subscription credentials, with categories and the common
  streaming services set up in advance (2026-12-20).
- For the household **and** per person; Vaultwarden is asked first, OpenBao next.
- OpsTend gets its own account in a Vaultwarden organisation with a collection for the
  household and one per person; it never sees a person's whole vault.
- It works with OpenBao alone.

## My calls (correct me)

- Bitwarden's own client as a bridge in a container, not the protocol in OpsTend's core.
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

- The image of the bridge: an image Bitwarden publishes and signs if there is one,
  otherwise built from source by OpsTend's builder.
- Which steps of the set-up Vaultwarden lets OpsTend's account do itself (making
  collections, giving people theirs), found in the proof.
- How a person's membership in the organisation is matched to the Directory person
  (mail address of the Directory).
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
