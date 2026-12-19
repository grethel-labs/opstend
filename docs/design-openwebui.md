# Open WebUI through the public entry

Status: approved by the owner on 2026-12-19. Implementation and live verification are pending.

## Goals

- Run Open WebUI as an OpsTend-managed application on a private fleet node. Publish its
  HTTPS origin through the existing external entry and its VPN passage.
- Sign in with an existing Directory account through authentik. Create the Directory
  group `openwebui` for ordinary users. Members of the Directory's general admin groups
  also have access. Each person has their own Open WebUI account and chats.
- Stream responses from the existing managed Inference Gateway using a dedicated
  application key scoped to local models. Keep Open WebUI data in an OpsTend backup volume.

## Non-goals

- A new inference engine, access to subscription or cloud models, a public model API,
  and integration with personal AI API keys.
- An OpsTend administration panel for chats or a new identity integration.
- Document retrieval, tool execution, web search, and public chat links in the initial
  deployment. The `chat` subdomain is reserved for Matrix.

## Anti-goals

- A person can access chats or use models without an authorized authentik login.
- A browser receives the gateway credential, or a request uses a shared key, client-side
  model connection, or fallback model provider.
- A failed install, restore, or identity configuration opens an anonymous route, enables
  password sign-in, or publishes a gateway port.
- A chat or its credentials end up in Git, job output, or deployment evidence.

## Constraints and decisions

- Use a curated adapter in the existing OpsTend repository. Run the official CPU image
  `ghcr.io/open-webui/open-webui` directly, pinned by release tag and digest. Qualify its
  startup command, read-only filesystem, persistent volume and outbound proxy on the
  Podman path. Keep application branding upstream.
- Native OIDC lets Open WebUI bind chats and roles to the signed-in person. Authentik
  checks group membership before issuing an authorization code. Open WebUI checks roles
  when it consumes the claims. Require the existing authentik MFA policy. Keep local
  passwords, self-registration, email-based account merging, and app API keys disabled.
- Use the same general admin groups as the personal AI keys, `admins` and `opstend-admins`.
  Either grants access and the Open WebUI admin role. Membership in `openwebui` grants
  access with the regular `user` role. Open WebUI promotes the
  first account to administrator on an empty database. Seed a reserved bootstrap account
  using the upstream startup settings, with a generated secret, disabled password sign-in
  and no corresponding authentik identity. This also protects initialization after data
  loss. Preserve that account when managing members or restoring data.
- Set the browser session lifetime to one hour. Group changes take effect on the next
  sign-in after the provider has seen the change. For immediate removal, also invalidate
  the Open WebUI session.
- Use OpsTend's `ai-model` wiring for the address, CA and key. Configure a single server-side
  OpenAI connection from the wiring at startup. Keep deployment settings authoritative over
  persisted settings, including after restore and key rotation. Retain the public trust roots
  for authentik and add the supplied gateway CA for verifying the private gateway.
- Permit outbound connections only to the OIDC host over HTTPS and the wired gateway
  over its approved TLS endpoint. Disable other providers, direct connections, public
  sharing and unneeded tools. Start without runtime model downloads or external services.
- Use approved OpsTend jobs for production changes. Order the changes so the authentik
  group bindings, deployment settings and private workload pass readback before the public
  route is enabled. Revert the publication first if any public acceptance check fails.

## Approaches considered

- Edge forward-auth plus an injected identity header would require a separate trusted-header
  contract and strict ingress isolation. Use native OIDC with the app's signed session, as
  the OpsTend Vaultwarden adapter does for sign-in.
- A Compose deployment on the public server would put workload state outside OpsTend's
  install, backup and rollback jobs. Use the existing entry for HTTPS and keep the workload
  on the private fleet.
- The public gateway listener requires person keys. An app-wide credential on that listener
  would mix browser sign-in with API identity. Use the private application API and its
  provisioned `local` app key.

## Interfaces

| Boundary | Contract |
| --- | --- |
| OpsTend adapter | Adapter and workload `open-webui`, container `web`, container port `8080/tcp`, publication-eligible. `GET /health` returns `200`. Backup-enabled volume `data` at `/app/backend/data`. No GPU. |
| Entry → Open WebUI | Public origin `https://openwebui.<domain>` on `443`, forwarded over the fleet's VPN to `open-webui/web:8080`. Use OpsTend web publication with `sign_in: none` for the native OIDC flow. Preserve host, HTTPS scheme, WebSocket upgrade on `/ws/socket.io/` and streamed responses. Unauthenticated `GET /api/models` returns `401`. |
| Open WebUI → authentik | Dedicated confidential application/provider with slug `opstend-client-open-webui`, authorization code flow and exact redirect `https://openwebui.<domain>/oauth/oidc/callback`. OIDC discovery is `https://auth.<domain>/application/o/opstend-client-open-webui/.well-known/openid-configuration`. Bind the synced Directory groups `openwebui`, `admins` and `opstend-admins` in `Any` mode. Request `openid email profile roles`. Require `sub`, `email` and an application-specific `roles` array with `user` for `openwebui` or `admin` for either admin group. The admin role wins on overlap. An account outside all three groups gets OAuth `access_denied` or an authentik denial page and no app session. |
| Adapter settings | Required `public_url`, `oidc_discovery_url`, `oidc_client_id`, `oidc_client_secret` populate `WEBUI_URL`, `OPENID_PROVIDER_URL`, `OAUTH_CLIENT_ID`, `OAUTH_CLIENT_SECRET`. Derive `OPENID_REDIRECT_URI` from `public_url`. Generate `WEBUI_SECRET_KEY` and `WEBUI_ADMIN_PASSWORD` in OpsTend. Set `WEBUI_ADMIN_EMAIL=open-webui-bootstrap@example.invalid`, `ENABLE_PASSWORD_AUTH=false`, `ENABLE_LOGIN_FORM=false`, `ENABLE_SIGNUP=false`, and `ENABLE_OAUTH_SIGNUP=true`. Map the `roles` claim via `ENABLE_OAUTH_ROLE_MANAGEMENT=true`, `OAUTH_ALLOWED_ROLES=user` and `OAUTH_ADMIN_ROLES=admin`. |
| OpsTend → Open WebUI | `uses: [{slot: ai-model, service: web, required: true, scope: local}]`. Consume `OPSTEND_AI_MODEL_URL`, `OPSTEND_AI_MODEL_TOKEN` and `OPSTEND_AI_MODEL_CA_FILE`. Set exactly one `OPENAI_API_BASE_URLS` entry ending in `/v1` and one `OPENAI_API_KEYS` entry. A missing dependency, credential or required CA prevents the app from starting. |
| Open WebUI → Inference Gateway | Private application API, TLS on gateway port `9445` in the reference adapter, with `Authorization: Bearer <application key>`. `GET /v1/models` gives `200` and `data[].id`. `POST /v1/chat/completions` with `model`, `messages`, `stream: true` gives `200` and `text/event-stream`. An invalid or revoked key gives `401 invalid_api_key`. An existing model outside the key scope gives `403 model_not_allowed`. The public listener on `9447` and the admin API are outside the connection. |

References: [Open WebUI deployment settings](https://docs.openwebui.com/reference/env-configuration/),
[authentik's Open WebUI integration](https://integrations.goauthentik.io/miscellaneous/open-webui/),
[OpsTend service wiring](reference/interfaces.md),
[Inference Gateway API](https://github.com/grethel-labs/inference/blob/main/docs/gateway.md).

## Work and dependencies

- **A · OpsTend adapter.** Own the adapter, its tests and usage notes in OpsTend. Test
  startup and its configuration contract on an isolated lab system. Hand off the merged
  PR and OpsTend version to B. The coordinator verifies CI and inspects the release before
  rollout.
- **B · Authentik and publication.** Own the site configuration, job previews, rollout
  and live acceptance. Create the Directory group `openwebui`, verify that authentik
  syncs it, and prepare the dedicated OIDC settings and test identities using the interface
  above. Wait for A's release on the target node and for approval of production
  job IDs before enabling the route. Use existing Authentik administration and OpsTend
  actions. Report any interface gap before proposing changes across repositories.

## Live acceptance and rollback

1. In a disposable unprivileged lab container, use the actual OpsTend install path and
   check private health, restart, backup and restore, and gateway credential renewal.
   Verify that an absent key or untrusted gateway certificate cannot yield a model reply.
   On empty storage, verify that the first real sign-in with only the `user` role stays
   a regular user and that the seeded account cannot sign in.
2. Read back the synced `openwebui` group, OIDC provider, redirect, application bindings
   and selected workload endpoint before publishing. Test a member of `openwebui`, an
   administrator outside `openwebui`, and an account outside all allowed groups. Reuse
   sessions during testing.
3. From an external network, verify HTTPS, authentik login and MFA, the callback, ordinary
   user permissions and denial for the outsider. Check unauthenticated API access, that
   direct public access to the workload port is unavailable, and that no public route was
   added for the gateway. Confirm that settings, chat history and tokens stay per account.
4. Verify the browser lists local models only and streams a real answer. Check gateway
   readback for the application key's local scope and model class, and verify that a known
   non-local model is refused without calling an external provider. Restart the workload
   and confirm a test chat persists. Test that removing an account's access denies a fresh
   login and revoking its Open WebUI session ends existing access.
5. On failure, reverse the entry publication through OpsTend and read it back from outside.
   For an abandoned deployment, revoke the OIDC client and gateway application key. Retain
   application data according to the agreed backup policy. Remove temporary groups,
   accounts, data and lab instances created for the test. Record any unverified item.
