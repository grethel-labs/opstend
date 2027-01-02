# Logs, reports and ways out

Part of operation ([ops.md](ops.md)). Nothing here is needed for the control plane to work.
Invariants OPS-11, OPS-13 and OPS-15 of [ops.md](ops.md) 5 belong to it.

## 1. Central logs

VictoriaLogs runs as a system service with 30 days, at most 20 GB and 300 MiB of memory.

- Agents send directly, over TLS, redacted at the source ([secrets.md](secrets.md)), from a position they remember.
- Server, application and instance come from fields a process cannot choose.
- Gaps are shown as gaps. If the store fails, everything else runs on and the server's own log remains.
- Devices send syslog to an agent of their site. Audit entries are not stored here; each server's daily digest of its log is.
- **Reading:** administrators all; operators without sign-in events; viewers only numbers; programs only with the right `logs`.
- **Signals:** own patterns (RE2, with a time budget) turn lines into findings. Two are built in: 20 failed sign-ins within 10 minutes, and a system service failing for 10 minutes. An incident leads to its lines.
- Another store (Loki, OpenObserve) can take the place behind `LogStore`.

## 2. Reports and ways out

- **Monthly report** as PDF and JSON, for auditors and insurers: time until security updates, open findings, hardening, last restore, who approved what.
- **Licence report** of an application's image, on request and bound to its digest: licences per package, packages without a known one, and what was examined. A scan that was cut short is `incomplete`. Violations are reported only for the categories named in the request.
- **Audit trail** to a receiver outside (syslog over TLS, or OpenTelemetry). Each entry carries its digest, and after a break it goes on where it stopped.
- **Alarms in:** Alertmanager and CloudEvents, through [api.md](api.md) 3.1, become findings with that source. **Out:** rules for Prometheus and boards for Grafana come with each release.

## 3. Test cases and phase

| Level | Cases |
| --- | --- |
| 2 | a hostile pattern stays within its time budget |
| 5 | the same suite for VictoriaLogs and each other store; reading rights per role; licence scan cut short |
| 6 | receiver of the audit trail away for a day, then complete; log store away, gap shown |
| 10 | a process forges its origin; a program without the right `logs` reads nothing; a line full of patterns |
| 11 | store full, limits of the agent hold |

Syslog of devices and alarms in: N4 · central store, signals, reading rights, reports: N5 · audit trail out, rules and boards: N6 · other stores: after N6.
