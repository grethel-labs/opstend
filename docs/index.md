# OpsTend

**A fleet of computers that looks after itself – across all your sites.** Servers, mini PCs,
VMs and containers run as one system with one simple app that watches, repairs, updates and
secures what runs on them, and asks you only when a person should decide. Software arrives
through adapters, and runs sealed in.

**[▶ Online-Demo / online demo](https://grethel-labs.github.io/opstend/demo/)** – click through
the whole app with example data; nothing to install, no AI, nothing really changes.

**[What OpsTend is](concept.md)** · **[Was OpsTend ist (deutsch)](de/konzept.md)** – the idea,
and honestly how far each part is today.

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
