# Notifications on your phone

OpsTend can tell you when it needs you, so you do not have to keep the app open: in
your browser (Web Push), through ntfy, by e-mail or to a webhook of your own. A change
that waits for approval can be approved right from the message.

## What is sent

- entries under **Operations → needs you** (marked as high priority with ntfy),
- changes the automation prepared that wait for your **approval**. Jobs you created
  yourself are not sent.
- under the update rule *autonomous* ([autonomous updates](app-updates.md#autonomous-updates)):
  an update that waits for you, one taken over and one taken back (for three days), each
  naming what a new version may do more than the running one; when an update is
  scheduled only if you turn on `scheduled_updates` for the channel,
- every **job that ends as failed or rolled back**, once, whoever asked for it: one
  sentence with the job's name and a link to its page ("the previous state is back" or
  "nothing was changed" where OpsTend knows that). It goes over the channel at once, and
  in the browser only to the persons who asked for or approved the job. Rejected and
  withdrawn jobs are not told. Where an incident about the same target is about to be
  told, its message names the job instead.
- a **Proxmox firewall of a datacenter or node that a job turned on**, once, to whoever
  approved the job: it is on, and from which of the people's networks in the preview no new
  connection was seen while it was watched, so open SSH and the web interface from there
  once. It goes over the channel and to that person's browser. Other jobs that worked stay
  silent.

A takeover of a job that cannot be saved for about a minute (another node took the lead
and the job stays "running") shows under **needs you**, with the job and the reason.

Each is sent once; all but what jobs report after it has lasted **two minutes**, so that something that sorts
itself out stays quiet. If it disappears and comes back, it is sent again. More than
three new ones arrive as a single message. If the server cannot be reached, OpsTend
tries again every half minute. Offers whose reason is gone are withdrawn.

Messages contain the names of machines and applications and a short reason, never
secrets or logs. The reason can quote an error message.

## With ntfy

[ntfy](https://ntfy.sh) has free apps for Android and iOS. Under **Settings →
Notifications**:

1. Choose **ntfy** and press **Make a random one** for the topic.
2. In the phone app, subscribe to that topic (and enter the server, if not ntfy.sh).
3. **Save and send a test**.

!!! warning "Public servers"
    On `ntfy.sh` anyone who knows the topic can read your messages. Use the random
    topic, a server with access control (enter its access token), or run your own ntfy.
    OpsTend can install one for you: **Applications → Add any software**.

If your own ntfy runs in the same fleet, it cannot tell you that its host failed.
Run it on another machine than the ones you worry about most, or use a public server.

An access token is stored encrypted and never shown again. It is removed when you
change the server address.

## In your browser (Web Push)

Every person can turn notifications on for each of their browsers: **Settings →
Notifications → Turn on in this browser**. No extra app is needed; on iPhone and iPad,
add OpsTend to the home screen first (iOS 16.4 or newer).

It follows the Web Push standards: the message is encrypted for that browser (RFC 8291),
so the browser's push service (Google, Mozilla, Apple) cannot read it, and OpsTend
identifies itself to it with a key of the cluster (VAPID, RFC 8292). The browser needs
an HTTPS address it trusts: the self-signed certificate of a fresh install is not
enough. Put a certificate your devices trust into `/etc/opstend/tls.crt` and
`/etc/opstend/tls.key` (owner `root`, group `opstend`) and restart OpsTend. The leader needs to reach the push service
on the internet.

A browser that was unsubscribed or reset is forgotten at its next message. Up to ten
browsers per person.

## By e-mail

Choose **E-mail** and enter the mail server, a sender and the recipients (separated by
commas). Encryption: **STARTTLS** (port 587) or **TLS** (port 465), as RFC 8314
recommends; the server's certificate is checked. **None** is only for a mail server on
the same machine or your own network. The password is stored encrypted and removed when
you change the server or user name. Messages are plain text with the header
`Auto-Submitted: auto-generated`, so that no automatic replies come back.

## Approving from the notification

Turn on **Approve from the notification** and choose the account that links approve
as. Then a change that waits for approval comes with a link:

- the link opens a page that shows the change; **Approve** or **Reject** decides - just
  opening it decides nothing, so mail filters and chat previews that look at links in
  advance do no harm;
- it works **once** and for **four hours**, only for that change as previewed: if the
  facts changed, OpsTend asks you to decide in the app;
- the account must still exist and be allowed to approve when the link is used;
  changes that need an administrator (removing nodes, VPN access) are never approved
  this way;
- in a browser notification, the link approves as the person who turned it on;
- turning the feature off makes every link sent so far invalid.

Whoever holds the message can approve as that account. Send links only where only you
read them: not to a public ntfy topic, not to a shared mailbox.

## With a webhook

OpsTend sends `POST` with JSON to your address. Redirects are not followed.

```json
{"type": "opstend.attention", "source": "opstend", "title": "…", "message": "…",
 "urgent": true, "link": "https://…/#/", "approve": "https://…/#/approve/…"}
```

With a **signing secret** (the settings make one), every message is signed as the
[Standard Webhooks](https://www.standardwebhooks.com) specification describes: the
headers `webhook-id`, `webhook-timestamp` and `webhook-signature` (HMAC-SHA256 over id,
time and body). Its libraries for many languages check a message with the secret as it
is, and refuse old ones. The secret itself is never sent.

Versions before 0.29 sent the secret as `Authorization: Bearer …` instead. A receiver
that checked that header must check the signature now.

## Monitoring

`/metrics` gives the state of the fleet in the Prometheus text format: nodes, machines,
updates, findings, services, applications and their newest backup, jobs. Read it with an
API token (*read only* is enough):

```yaml
scrape_configs:
  - job_name: opstend
    scheme: https
    authorization: {credentials: ot_…}
    tls_config: {ca_file: opstend.crt}
    static_configs: [{targets: ["opstend.example:8443"]}]
```
