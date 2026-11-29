# OpsTend

Your homelab and small-office infrastructure, run by itself: Proxmox, Linux servers,
containers and UniFi networks in one app that watches, explains, scans, updates and
repairs – and asks before anything risky.

## Start here

| I want to … | Go to |
| --- | --- |
| install and set up | [Einrichten und verbinden](guide/de/start.md) · [Set up and connect](guide/en/start.md) |
| learn the app | [Anleitung](guide/de/daily.md) · [User guide](guide/en/daily.md) – annotated screenshots of every area |
| describe my setup in a file | [`opstend apply`](reference/apply.md) |
| script it | [HTTP API](reference/api.md) with API tokens |
| know what keeps it safe | [Security](security.md) |

## Install

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Open the setup link the installer prints.

![Operations page](screenshots/operations.png)
