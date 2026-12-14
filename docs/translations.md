# Translations

OpsTend speaks English, German, French, Italian and Spanish. English is the source: every
text in the code is English, and `src/opstend/locales/<lang>.json` maps it to the other
languages. The tests fail when a text is missing in a catalog or when a placeholder such
as `{name}` differs (`tests/test_i18n.py`).

The French, Italian and Spanish catalogs were translated with AI from English, with the
terms below, and have not yet been read by native speakers. Corrections are welcome as
pull requests that change only the catalog. The translated pages of the documentation
(operations, security, backups and the others listed in `tests/test_languages.py`) were
translated the same way; the tests check that each keeps the headings, code and links of
its English page.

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
