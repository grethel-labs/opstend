# Design: sections of applications in the navigation

Status: approved by the owner on 2026-12-22. Nothing of this is built yet. Written from the code of release
1.92; nothing was tried live.
Mockup: board *Leiste* (`Sidebar.dc.html`) on the design canvas of the applications shop.
The other part of the same order is in
[people in the Directory](design-accounts-directory.md).

Lines marked **(coordinator)** are decisions the coordinating session made on
2026-12-21 so that the design could be written; the owner approved them with this
document. Lines marked **(decided 2026-12-22)** were proposals that the owner settled
with the approval.

The web part builds on the coming system of interface elements (its own design, not
approved yet); building it starts after that.

## Why

The owner's order of 2026-12-21: applications can put the pages of their settings into
OpsTend's left navigation as sections, and for OpsTend's own system services that is
the default.

Today the navigation is a fixed list of twelve entries (`web/src/App.tsx`). The pages
an application brings ([panel v1](design-publishing-and-panels.md)) and its tab
*Settings and secrets* ([design](design-app-config.md)) are tabs on the application's
page, two clicks from anywhere: Applications, the application, the tab. For system
services there is a third place, Settings, with thirteen tabs, five of which belong to
one system service each (Accounts, Secrets, Inference, Public access, Storage). So the
settings of the secrets service are in three places: its tab, its panel and a tab of
Settings.

## The owner's four conditions

The owner approved this design on 2026-12-22 with four conditions. Each is kept like
this:

1. **Easy to use.** A setting of an application is found under the application's name
   in the navigation, one click from anywhere.
2. **Uniform.** Every section looks the same: one line, the same kind of entries, and
   the page *Settings and secrets* as the place of every setting, for system services
   and for other applications alike. An application cannot style its section.
3. **One abstracted system, no special way per application.** There is one way into
   the navigation, the adapter key `panel.navigation`, and one way to declare a
   setting, the settings system
   ([settings and secrets of an application in one place](design-app-config.md)).
   OpsTend's own pages for a slot use the same key: OpsTend declares them in the same
   form as an adapter does, and the same code lists and draws them.
4. **Zorec can do all of it.** What a section shows is a setting Zorec can ask for by
   name: an administrator's default is changed by a job a person approves; a person's
   own choice is changed by Zorec for the person it is working for, through the same
   interface the switch uses. Every setting on a section's pages is set through the
   settings system, as a job with approval; no switch exists that only a mouse reaches.

## Goals

1. An adapter can say which of its pages appear in the navigation, under one line with
   the application's name.
2. System services appear there by default; other applications when a person pins them.
3. The settings of a system service are in one place: its section. The five tabs move
   there, and old links keep working **(coordinator)**.
4. The navigation does not grow without bound, on a phone either.
5. Each person can hide and show sections; an administrator sets what a new person
   sees **(coordinator)**.

## Non-goals

- New page types. A section links to pages that exist: panel pages, the settings tab,
  and OpsTend's own pages for a slot.
- An application drawing its own interface inside OpsTend.
- Changing the bottom bar of the phone view.

## Anti-goals (failure even if it works)

- A page that could be reached before cannot be reached after.
- An adapter can put text, a link or a symbol of its own making into the navigation
  that OpsTend did not check.
- A viewer sees an entry that leads to a page they may not open.
- The navigation needs scrolling on a laptop with the default fleet.

## Approaches considered

**a. One line per application that opens to its pages (chosen, coordinator).** The
navigation gets a group *System services* and a group *Pinned*. A line shows the pages
under it while one of them is open. Collapsed, a fleet with six system services adds
six lines.

**b. Every page its own entry.** Nothing to open, but six services with four pages
each are twenty-four entries.

**c. One entry per slot that leads to today's page.** Short, but it is not what the
order asks for: no sections, and settings stay scattered.

## Design

### What an adapter says

A new key inside `panel:`:

```yaml
panel:
  navigation:
    title: {en: People and sign-in, de: Personen und Anmeldung}
    icon: people
    pages: [people, groups, sign-in, config]
  pages:
    - id: people
      role: operator
```

- `pages`: ids of the panel's own pages, in the order shown, and the fixed id `config`
  for the tab *Settings and secrets*. At most six **(coordinator)**; a seventh is an
  error when the adapter is checked, not something cut off silently.
- `title`: optional. Without it the line carries the application's name. For an
  application that fills a slot OpsTend uses the slot's own title ("Secrets", not
  "OpenBao") and shows the application's name small beside it.
- `icon`: one name from OpsTend's own set of symbols. An unknown name is an error. No
  image, no URL.
- `role` on a page: the lowest role that sees the entry (`viewer` by default). It can
  only raise what OpsTend itself asks for the page: `config` is never shown below
  operator.
- An application with settings but no panel can write `panel: {navigation: {pages:
  [config]}}`. An application with neither pages nor settings has nothing to put there,
  and its page says so where the switch would be.
- An adapter without `navigation` is shown as today. A node of an older release
  ignores the key.
- `opstend panel check` checks the key; the published schema of `panel:` gets it.

### What OpsTend adds for its own slots

Some pages of a system service are OpsTend's, not the application's (declared by
OpsTend with the same key, see condition 3): *People*, the
overview of all secrets, storage locations, the settings of the public entry, the
model table. OpsTend adds them to the section of the application that fills the slot,
before the adapter's pages. They count toward the six. When a slot is filled by
something OpsTend does not run (an outside provider) or by nothing, the section shows
OpsTend's own pages alone, so the settings are always found in the same place.

The five tabs of Settings move like this:

| Tab today | Section | Page |
| --- | --- | --- |
| Accounts | People and sign-in | People; Sign-in (the provider's settings) |
| Secrets | Secrets | Overview; Settings |
| Inference | AI models | Models |
| Public access | Public access | Settings |
| Storage | Storage and backups | Storage locations |

`/settings?tab=users` and the other four addresses lead to the new page. Settings keeps
eight tabs. A person's own password and second factor stay under *Sign-in security*.

### What a person sees

- **Group *System services***: every running application that fills a slot OpsTend
  uses, and declares `navigation`, on by default. At most six lines are shown **(decided 2026-12-22)**, in the
  fixed order of the slots; the rest is behind *more*.
- **Group *Pinned***: other applications, off by default. A switch *Show in the
  navigation* on the application's page and one list under Settings → Appearance turn
  them on. At most four are shown **(decided 2026-12-22)**.
- A line shows its pages while one of them is open, and closes when the person goes
  elsewhere. Nothing stays open by itself.
- A sandbox never appears. An application that is stopped or has failed stays, marked,
  so that its settings can be reached to repair it.
- The choice belongs to the person and follows them to every device (kept on their
  account). An administrator sets the default for people who have not chosen. The
  emergency account sees the defaults.
- **Phone**: the bottom bar stays. *More* opens the same groups as a list; a section
  opens in place.
- Zorec's page tour and the search know the new places.

### Rules that keep it safe

- OpsTend renders the title as text, escaped, cut at 40 characters; the symbol comes
  from its own set; the link is built by OpsTend from the workload's id and the page
  id. An adapter cannot name a target.
- The server sends each person only the entries their role may open. Hiding in the
  browser is not the check.
- A draft adapter in a sandbox cannot add to the navigation; the key takes effect when
  the application is in operation.
- An update of an adapter that adds a page to the navigation shows that in the update's
  preview.

## Constraints

- The pages of applications on the Proxmox LXC runtime do not run yet (#525). Such an
  application gets its `config` entry only, until that is built.
- The settings tab, the secrets overview and the subscriptions pages are being built
  now by other sessions. This design moves links to them and changes none of them.

## Order and testing

Finished means tried in a browser on a real fleet, on a laptop and on a phone-sized
window: a system service's section with its pages, an application pinned and unpinned,
a viewer who does not see `config`, the five old addresses, an adapter with seven
pages refused, and a second person whose choice differs.

| Session | Repository and files | Depends on |
| --- | --- | --- |
| G' | opstend: `workloads/panel.py`, `workloads/catalog.py` (the key and its check), the API that lists a person's sections, the stored choice | after the session that builds the settings back end has merged |
| U5 | opstend `web/`: `App.tsx`, the Settings page, redirects, the switch on the application's page | G', and after the session that builds the settings tab; after the element system is approved and built |
| service repositories | `navigation` in the adapters of identity, directory, inference, advisories and in OpsTend's catalog entry for OpenBao | G' released |

## Calls made by the builder

None yet.
