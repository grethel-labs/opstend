"""The public entry: how applications become reachable under a host name over HTTPS.

The slot `public-entry` has three providers:

* **none** (default): nothing is published. A port declared `public` is reachable in the
  local network only, and the app says so.
* **managed**: OpsTend runs the entry itself: Caddy from the curated adapter `caddy`, on
  a node a person chooses (and, if wanted, on a second one). OpsTend generates Caddy's
  whole configuration from the publications, has Caddy validate it, loads it without
  dropping connections and checks from the entry node what is served.
* **external**: a reverse proxy somebody else runs. OpsTend only lists, for each
  publication, the host name and where to route it, and counts the application as
  reached from the internet.

`caddy` builds the configuration, `preflight` checks a name before it goes live,
`hostside` is the part that runs as root on a host (firewall rules for the entry), and
`service` carries out the jobs.
"""
