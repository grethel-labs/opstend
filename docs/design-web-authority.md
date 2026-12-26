# Design: one certificate authority for the web app

Issue [#716](https://github.com/grethel-labs/opstend/issues/716). Without it, every computer's
web app has a self-signed certificate of its own: after a renewal, or on another computer,
every browser, AI client and the public entry has to be told again.

## What it does

A person turns it on once (**API access** → *Certificate of the web app*). OpsTend then has an
authority of its own for the web certificates of all computers, whose certificate people and
programs trust once. It is not the cluster's authority for the nodes, and signs nothing but
server certificates for the web app.

Turning it on is a job that only a signed-in person can approve. Browsers warn once more, and
programs stop connecting until they have the authority. The computers change one after the
other; each checks that its web app answers with the new certificate and otherwise keeps the
old one. What did not work is said on the job.

## Where the key lives

A file on the controllers, beside the cluster's own, handed to a new controller sealed for it.
It needs no password manager and survives the loss of a controller. It is part of the
encrypted copies of OpsTend's state. Taking over one controller allows signing within the
limits below; taking over another computer yields only that computer's own certificate, as a
controller signs only the names written down for it, never a name another computer uses.

Rejected: sealed in the cluster's data (every computer with the data key could open it);
OpenBao's PKI (stops working when OpenBao does).

## Limiting the damage

The authority carries **name constraints** (critical), server authentication only, and may not
make further authorities.

| Choice | It may vouch for |
| --- | --- |
| What my computers use (default) | the private networks the computers are in (at most /16, or /64 for IPv6), the private endings they use (`.internal`, `.local`, `.home.arpa`), their other full names and public addresses exactly, and the computer itself |
| All private networks | in addition every private network and those three endings |
| Only these computers | exactly today's names and addresses |

A computer reads its network from its own interface; where that is not known, only its address
is permitted.

A permitted name permits everything below it. A short name of letters only (`box`) could be a
top-level domain, so it is permitted only when a person asks for it; names with a digit or a
hyphen cannot be one.

Checked with OpenSSL 3.5 and curl, Python 3.15, Chromium 161 and Firefox 162 on Linux: names
and addresses outside the limits are refused. **Not checked:** Safari and iOS, macOS, Android.

With a stolen key, somebody on the way between you and a device could pose as a device inside
the limits, never as a public website. Browsers keep no list of withdrawn certificates for such
an authority, so certificates last 90 days and are renewed like the nodes' own. The authority
lasts five years. It uses P-256: browsers accept no post-quantum certificates yet, the key
exchange stays `X25519MLKEM768`.

## What stays as it is

- Without doing anything, nothing changes.
- Back on one computer: `opstend web-certificate --own`, then restart. It serves its own file
  again until somebody turns the authority on again.
- A certificate of your own (`--tls-cert`) is never replaced.
- The file a computer was started with is not touched. A certificate of your own put there
  is served again. After `opstend web-certificate --renew`, or after the controller moved, the
  computer takes a certificate of the authority again by itself.
- A computer that joins afterwards takes a certificate by itself.
- A computer whose address changed gets no further certificate until a person confirms it; a
  finding and the page say so, with the job.
- 180 days before the authority ends, a finding and the page ask to replace it.
- Published names that lead to the web app are switched to the authority in the same job,
  computer by computer; they do not answer for a moment. These are the names that check exactly
  the certificate a computer serves (whoever confirmed it), and the names that lead to it and
  check an authority of OpsTend other than the one that holds afterwards. If one cannot be
  switched, its computer serves its earlier certificate again. Other checks are left alone.
- A computer is never moved to another authority by itself. One that a replacement did not reach
  keeps its certificate; a finding and the page say it is not switched yet, with the job.
- A certificate is renewed when less than the configured days, and never more than half its life,
  remain, and only if the new one lasts at least a week longer. A renewal that failed is tried
  again after an hour.
- Its names may not be covered: the page names them, the place where computers are added says it,
  and a person can make a new authority that covers them, which every device trusts once.
- Turning it on again keeps the authority people trust, as long as it may vouch for every
  computer's address. Otherwise the job says that everybody has to trust a new one.
- A lost or stolen key: *Replace the authority*. Everybody trusts the new one again and removes
  the old one by hand.
