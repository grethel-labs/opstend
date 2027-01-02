# Web app

## 1. Purpose

The web app shows what is, what it means and what a person can do, in the same order on every page.
It draws descriptions ([api.md](api.md) 2.1); few pages are written by hand.
It holds no rule of its own: what is allowed, risky or true is said by the server.

Related: [conventions.md](conventions.md) (W-1 to W-12, X-1 to X-5), [zorec.md](zorec.md), [repo.md](repo.md).

## 2. Objects

This area owns no kind. Three records per person belong to it:

| Record | Content | Stored | Life |
| --- | --- | --- | --- |
| Settings | language, notification language, theme, light or dark, whether the page follows the mood of the house, pinned applications, hidden services (an administrator sets the default), expanded places, map arrangement, start page, quiet Zorec | server, `/me/settings` | with the person |
| Draft | per object and field: typed value and the server value it is based on | browser, encrypted; the key comes from the server and only for this person | sent, discarded, 7 days, or sign-out |
| Device preferences | theme and language before sign-in | browser, readable | until cleared |

Secrets are never part of a draft. Signing out, another person or another role deletes drafts, key and cache in all tabs.

### 2.1 Folders

```
web/src/
  api/generated/   client, never edited by hand
  data/            only place that calls the server; queries, events, drafts
  preferences/     only place for readable browser storage
  app/             frame, navigation, sign-in, search, halt, Zorec
  views/           standard page, table, form, timeline, map: drawn from descriptions
  pages/           pages written by hand
  texts/           frame and hand-written pages; areas bring their own
```

Direction: `pages → views → data → api`. A lint rule refuses the other way.

### 2.2 Navigation: ten areas

| Area | Kinds | First question it answers |
| --- | --- | --- |
| Operations | Incident, Halt | Is something broken? Must I do something? What happened by itself? |
| Systems | Node, Site, Machine, Disk, ExternalSystem | What runs where, and is it well? Who holds the memory? |
| Applications | Application, Instance, Package, Service | What do I have, what can I add? |
| Network | Network, NetObject, NetRule, Gateway, Publication, VpnPeer, DnsZone | Who can reach what? |
| Jobs and log | Order, Run, Note, log | What was done, by whom, and why? |
| Security | Opening, Finding, LedgerEntry, Certificate, Access | How far is an attacker from my data? |
| Updates | versions, Window | What is new, what waits? |
| Subscriptions (administrators) | paid services and their limits | What do I pay for? |
| Cluster and roles | controllers, control plane | Does management survive a failure? |
| Settings | eight tabs | – |

"Jobs and log" keeps its name in the navigation; the objects in it are called orders.
**System services** are up to six sections of their own, each with up to six pages: People and sign-in (Person, Group, AppAccess), Secrets, AI models, Public access, Storage and backups (Volume, StorageTarget, BackupSource, BackupPoint), Logs. **Pinned** holds up to four applications, chosen by the person. Each kind names its page; a package cannot add an area.
Aside: My API keys, Your fleet on one sheet, My subscriptions, Account.
A person with only the role `user` sees My applications, My API keys (with the right `ai`), My subscriptions and Account.

| Width | Navigation |
| --- | --- |
| from 1,100 px | full rail |
| 700 to 1,099 px | narrow rail; what does not fit is under "More" |
| below 700 px | bar at the bottom, one place per 76 px, the last one is "More" |

Addresses of 1.x lead to the new page; a test opens all of them.
With a single server, pages drop what needs a second one, and Systems says what a further server would give.

### 2.3 Settings: eight tabs

| Tab | Content |
| --- | --- |
| Automation | the level, exceptions by area, application, server, site and risk with questions saved or caused in 30 days; windows, day of the bundle, the always-ask list, second person (off by default) |
| Zorec & AI | model choice, providers outside, command mode, research, powers, "work for other AI agents" |
| Connections | file sources, repositories, tool sources, package sources |
| API access | accesses, ready connections |
| Notifications | ways, quiet hours, test message, language |
| Sign-in security | emergency account, second factor, passkeys, sessions |
| OpsTend backup | own backup, emergency sheet, practice restore; two results side by side: the automatic test without the code, and the test by a person with the code, with a reminder every half year that can be switched off |
| Appearance and language | theme, light or dark, language |

### 2.4 Three depths

| Depth | Shows | Rule |
| --- | --- | --- |
| 1 Meaning | a sentence, its state, the next step | no product name, no term without explanation |
| 2 Values | numbers with unit, reference, usual range, source and age | peculiarities of a system, with its name |
| 3 Original | the unchanged answer, log line or file | loaded on request |

What a person expands stays expanded for that person; there is no expert mode. "Usual" comes from 28 days; below 7 days the page says "no comparison yet".

| `shape` | Element |
| --- | --- |
| `measure` | `Measure` |
| `state` | `State` |
| `history` | `Beat`, `Timeline`, `Trend` |
| `relation` | `HostBox`, `ObjectMap` |
| `text` | `Excerpt` |
| `change` | `Change` |
| `effects` | `Effects` |

### 2.5 Pages

**Standard page** of every kind, always in this order: state → what to do → context → values → settings → history. Hints from a fixed list add a table, form, timeline, flow or map.

**Written by hand:** Operations, set-up guide, install page, console, catalogue, Security, the sheet, the map, and the emergency page without connection. Each needs a reason in `pages/REASONS.md`.

Pages of packages are only described; their HTML, style or script is never shown. An own interface of an application is a publication with its own address.

### 2.6 Preview and approval

Every change shows the same five lines before the button:

| Line | Answers |
| --- | --- |
| Interruption | who cannot work, how long |
| Data | what is copied, changed or lost |
| Openings | who reaches more or less afterwards |
| Way back | exact, compensating or none, and until when |
| Cost | memory, space, time, money |

| Risk | Own change | Change from somebody else |
| --- | --- | --- |
| `light` | runs at once, band with "Undo" | waits, or by rule |
| `noticeable` | preview and one click in the same window | card with approve and the three declines |
| `serious` | the same click with a passkey, under the signing name | card with passkey, same rule |

Several waiting orders, chosen by hand or the whole weekly bundle, take one confirmation. A waiting order can be set to now, the next window or a time. The button is named after the deed. Typing the name is asked only for final loss. Anybody may leave after approving; progress stands at the object, in the list and in Operations. A card says what happens without an answer.

| Case | The page |
| --- | --- |
| Opened under the published name | says before the button that this is confirmed inside, and leads to the same order under the signing name ([api.md](api.md) 4.2), or shows how to get the VPN |
| Several servers, or ledger entry and once-proof together | one touch for all. It lists the servers that do not answer: deletion follows there on their return, anything else becomes an order of its own that asks again |
| Approver was locked | the order is back as a card: "approved by a locked person, please decide again" |
| A key is lost or stolen | any other passkey suspends it; the code, entered at a server, lifts that or ends the key for good. A running request with the code shows its remaining time per server; meanwhile no passkey signs anything large |
| `automatic` without independent timer and watchdog, or with fewer than three votes | cannot be chosen, and the reason stands beside it |
| Something ends soon | the page **Expires** under Security lists accesses, rules, openings and powers of the next 30 days; one confirmation extends the chosen ones |
| Restore | the present state is saved first; a person may leave that out after a warning |

The map follows the same way: switch editing on → gestures collect a draft → one preview → one order. Everything in the map is also in the list beside it. The map, as filtered, can be saved as a PlantUML file.

**Catalogue and install**: four steps as expandable lines of one page with a complete proposal. **Systems** draws the memory of a server as one bar: system, applications, machines, trials, graphics, unknown, free, and who would be ended first. **Storage** draws each server from disk through pool to volume, per layer written, assigned and free; what no source has measured is `unknown`. A volume is enlarged there ([storage.md](storage.md) 3.1).

## 3. Ports

| Needed | For |
| --- | --- |
| Routes, events and `GET /types` of [api.md](api.md) | everything |
| `POST /can` | each disabled control says why, and what helps |
| `GET /me/draft-key` | reading drafts after a new sign-in; `denied` for anybody else |
| Runs of [zorec.md](zorec.md) | conversation |
| `@grethel-labs/design` | elements, drawings, theme, lint |

Offered to Zorec, tests and guides, as the page register:

| Function | Result |
| --- | --- |
| `page.ready()` | resolves when the content is complete; mirrored as `data-ready` |
| `page.index({under, from})`, `page.tree()` | elements with id, kind, name, state, actions; 50 rows, then `more` |
| `page.mark(id, kind, why)`, `page.clear(owner)` | visible mark, moves nothing |
| `page.invoke(id, action, input)` | fills, opens, shows; refuses what is `person_only` |

Of a typed value the register gives only "filled" and its length, unless the person switches sharing on. Secret fields give only "set" or "empty".

## 4. Flows

| Operation | Repeat | Turning point | Way back |
| --- | --- | --- | --- |
| Load a page | `safe` | – | – |
| Save a draft | `safe` | – | discard |
| Send a change | `safe` with the key kept in the draft | `202` | undo of the order |
| Sign out | `safe` | drafts deleted | none |

### 4.1 Loading

- All queries of a page start together; content appears from top to bottom. Each element reserves its space from the description.
- A page shows one of four states: loading, empty, error, content. From 1 s a sign, from 5 s the step, from 30 s an estimate.
- Events change values in place. New rows wait behind "3 new" while pointer, finger or focus is in the list.
- Without connection an open page keeps its last state with the time; buttons say why they wait. After reloading without connection only the emergency page is there: address by number, commands at the server.
- After `gone/watch_expired` everything is read again, without losing drafts or the place on the page.

### 4.2 Drafts

- One store holds every draft. A new server value never overwrites: it stands beside, "meanwhile: 8 GB".
- Leaving asks once for the whole page. Changing the theme or language loses nothing.
- If the session ends while typing, sign-in opens over the page.
- A sent draft stays until the order exists; the same key prevents a second one.

### 4.3 First visit

Set-up first asks "new" or "restore from a copy"; the second chooses storage place and state in the app, and the code is typed in the terminal of the empty machine, offered first as the safe way, or after a warning into this page ([recovery.md](recovery.md) 1). Then it asks only what cannot be read off: who you are, where copies go outside, the emergency sheet with a check of its last characters, and what comes first. The emergency account exists first; the passkey follows once name and certificate exist. Obstacles stand before the one confirmation. Afterwards `GET /setup` fills "What do I have to do" until it is empty.
The sheet and the tour lead through the real pages and can be switched off.

### 4.4 Frame

Every page has: search with Ctrl K, **Halt**, notifications, Zorec at the bottom right, the age of the data if it is old. Zorec's figure stays in this repository; its gestures and moods come along, it dozes after 45 s, keeps still with reduced motion, and never covers focus or a button.

### 4.5 Design library

- The app can be installed on phone and computer like a native one.
- The library is a package pinned to an exact version, or to a commit until it is published. Theme `sketch` by default.
- `<Design theme scheme>` wraps the app; only its elements are used. Missing elements are added there, not here.
- Meaning stays here: the library knows no server and no order.
- The content security policy allows own sources only: no inline script, no foreign host, no frame around us. The library works under it.

### 4.6 Languages and accessibility

- Five languages for our texts, complete in every release (X-3). A foreign package without the language shows English with a mark.
- Language belongs to the person and covers errors, notifications and Zorec's fixed lines. German uses "du".
- WCAG 2.2 AA. Targets at least 44 px, text at least 12 px, contrast 4.5:1 in light, dark and forced colours. No sideways scrolling from 320 px; each way is tested at 390 px.
- Every drawing has its sentence and a table. Every drag has a way by tapping and by keyboard. What is finished is announced once.
- Overview readable within 5 s at 256 kbit/s, with at most 100 KB of data after the first visit (unproven).

## 5. Invariants

| No. | Invariant |
| --- | --- |
| WEB-1 | Nothing clickable moves when data arrives: 0 px |
| WEB-2 | No typed value is lost by new data, reload, lost connection or expired session |
| WEB-3 (security) | After sign-out the browser holds no draft, key, answer or token |
| WEB-4 (security) | Browser storage never holds readable fleet data or any secret |
| WEB-5 | `unknown` is never drawn as healthy, zero or empty |
| WEB-6 | Every change shows five lines before the button |
| WEB-7 | Every disabled control names reason and remedy, also by keyboard and touch |
| WEB-8 (security) | No text from the server, a package or a model is executed, and none loads a foreign image |
| WEB-9 (security) | Only a person's own input can approve; `page.invoke` refuses it |
| WEB-10 | Every kind has a page, also one a package brought today |
| WEB-11 | Everything in the map is in the list |
| WEB-12 | No page calls the server past `src/data` |
| WEB-13 (security) | No page has a field for the code of the emergency sheet, except the check of its last characters and, after a warning, the first page of an empty installation |
| WEB-14 | Before a confirmation the page names every server it covers and every one that is silent |

## 6. Patterns

P5 · P8 · P9 · P13 · P18 of [patterns.md](patterns.md).

## 7. Test cases

| Level | Cases |
| --- | --- |
| 1 | own button, literal colour, text in code, call outside `data`, missing language |
| 2 | draft against changed server value; sentence of each shape |
| 4 | page of every kind from its description; description of a foreign kind |
| 9 | all in Chromium, Firefox and WebKit: each answer held back alone, measuring movement; typing during reload, cut line and expired session; storage empty after sign-out; `serious` order opened under the published name; order with one silent server; order of a locked approver; stolen key suspended, then ended with the code; restore on an empty machine; extending ten ends at once; saved map drawn by PlantUML; layers of a server read, a volume enlarged; each source silent; the ten main ways at 390 px, 320 px, by keyboard and with axe; light, dark, forced colours; all addresses of 1.x |
| 10 | script in names, logs and package texts; frame around the app; model answer with an image address |
| 11 | 200 machines and 1,000 rows; a page with 5,000 registered elements |
| 12 | Zorec finds, marks and fills an element in every area |

## 8. Phase

| Phase | Arrives |
| --- | --- |
| N1 | frame, sign-in, set-up guide, standard page, install, orders, drafts |
| N2, N3 | servers, moves, cluster, machines, console |
| N4 | signing name, **Expires**, network, people, sign-in, portal, the map for looking |
| N5 | keys and code, security, updates, logs, storage in full |
| N6 | all ten areas, editing in the map, the sheet, Zorec, looks and languages of packages |

## 9. Limits

- The browser trusts the control plane: a taken-over one can show A and have B signed. The command line is the second way.
- Automatic checks find dead ends, not confusion; people must try each major version.
- Whether the map stays readable above 150 nodes is (unproven); groups fold from there.
- Old browsers below the library's minimum get a plain page that says so.
