# Notifications on your phone

OpsTend can tell you when it needs you, so you do not have to keep the app open.

## What is sent

- entries under **Operations → needs you** (marked as high priority with ntfy),
- changes the automation prepared that wait for your **approval**. Jobs you created
  yourself are not sent.

Each is sent once, after it has lasted **two minutes**, so that something that sorts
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

## With a webhook

OpsTend sends `POST` with JSON to your address. Redirects are not followed.

```json
{"type": "opstend.attention", "source": "opstend", "title": "…", "message": "…",
 "urgent": true, "link": "https://…/#/"}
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

## Not supported yet

Notifications from the installed web app itself (Web Push), e-mail, and approving from
the notification.
