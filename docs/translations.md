# Translations

OpsTend speaks English, German, French, Italian and Spanish. English is the source: every
text in the code is English, and `src/opstend/locales/<lang>.json` (with the files under
`locales/new/`, see below) maps it to the other languages. The tests fail when a text is missing in a catalog or when a placeholder such
as `{name}` differs (`tests/test_i18n.py`).

The French, Italian and Spanish catalogs were translated with AI from English, with the
terms below, and have not yet been read by native speakers. Corrections are welcome as
pull requests that change only the catalog. The translated pages of the documentation
(operations, security, backups and the others listed in `tests/test_languages.py`) were
translated the same way; the tests check that each keeps the headings, code and links of
its English page.

## A text inside a text

A translated text that goes into another one is a parameter of `tr` (or part of
`i18n.joined`), never part of an f-string, a `+`, a `join` or `str()`: those keep only the
words of one language, which then stand inside a sentence of another.
`tests/test_i18n_flatten.py` looks for this; it does not yet cover `zorec/`.

## Adding a text

A new text does not go into the four catalogs: changes open at the same time collided there
again and again. It goes into a file of your branch under `src/opstend/locales/new/`, one
for all languages, which the app lays over the catalogs. Write it with

```sh
python3 scripts/sort_locales.py --add <<'JSON'
{"Restart {service}": {"de": "…", "es": "…", "fr": "…", "it": "…"}}
JSON
```

which names the file after the branch and keeps it in order. Changing or removing a text
that is in a catalog is done in the catalog. A branch that already added to the catalogs
and now conflicts runs `python3 scripts/sort_locales.py --move origin/main` after
`git merge origin/main`: its additions move into its own file, the catalogs become those of
`main`. From time to time one of the maintainers runs `python3 scripts/sort_locales.py
--fold`, which moves all these files into the catalogs, as a small change of its own.

## How people are addressed

| Language | Address | Example |
| --- | --- | --- |
| German | du | „Gib deinen Code ein.“ |
| French | vous | « Saisissez votre code. » |
| Italian | tu | «Inserisci il tuo codice.» |
| Spanish | tú | «Introduce tu código.» |

## Terms

| English | Deutsch | Français | Italiano | Español |
| --- | --- | --- | --- | --- |
| Operations (start page) | Betrieb | Exploitation | Operatività | Operación |
| Systems | Systeme | Systèmes | Sistemi | Sistemas |
| Application | Anwendung | Application | Applicazione | Aplicación |
| Job | Auftrag | Tâche | Operazione | Tarea |
| Approve | Freigeben | Approuver | Approvare | Aprobar |
| Incident | Störung | Incident | Problema | Incidencia |
| Pending decisions | Anstehende Entscheidungen | Décisions en attente | Decisioni in sospeso | Decisiones pendientes |
| Host | Host | Hôte | Host | Host |
| Node | Knoten | Nœud | Nodo | Nodo |
| Leader (of the cluster) | Leader | Leader | Leader | Líder |
| Voter | Voter | Votant | Votante | Votante |
| Sandbox | Sandbox | Bac à sable | Sandbox | Sandbox |
| Adapter | Adapter | Adaptateur | Adattatore | Adaptador |
| Catalog | Katalog | Catalogue | Catalogo | Catálogo |
| Backup | Backup / Sicherung | Sauvegarde | Backup | Copia de seguridad |
| Restore | Wiederherstellen | Restaurer | Ripristinare | Restaurar |
| Storage location (outside the fleet) | Speicherort | Emplacement de stockage | Posizione di storage | Ubicación de almacenamiento |
| Recovery code | Wiederherstellungscode | Code de récupération | Codice di ripristino | Código de recuperación |
| Maintenance window | Wartungsfenster | Fenêtre de maintenance | Finestra di manutenzione | Ventana de mantenimiento |
| Kill switch | Notschalter | Arrêt d'urgence | Interruttore di emergenza | Interruptor de emergencia |
| Setup code | Einrichtungscode | Code de configuration | Codice di configurazione | Código de configuración |
| Connection code | Verbindungscode | Code de connexion | Codice di connessione | Código de conexión |
| Viewer / Operator / Administrator | Betrachter / Bediener / Administrator | Lecteur / Opérateur / Administrateur | Osservatore / Operatore / Amministratore | Observador / Operador / Administrador |
| Secret | Geheimnis | Secret | Segreto | Secreto |
| Sealed in (isolated) | abgekapselt | isolé | isolato | aislado |
| Fleet | Flotte | Parc | Flotta | Flota |
| Site | Standort | Site | Sede | Sede |

Names stay as they are: OpsTend, Zorec, OpenBao, Proxmox VE, UniFi, WireGuard, Podman,
and the names of commands, files and API fields.
