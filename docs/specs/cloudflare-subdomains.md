# Spec: a Cloudflare subdomain per app

**Status:** Approved (2026-12-26) · **Milestone:** backlog · **Design:** `docs/design/tunnels.md`

## Goal

The admin gives any app, store, compose or custom, its own public address such as
`hermes.example.com`, from Athena. Athena adds the tunnel route and the DNS record, so
nobody has to open the Cloudflare dashboard per app.

## Non-goals

- Creating the tunnel, buying a domain or moving it to Cloudflare.
- Subdomains with quick tunnels, Tailscale or ngrok.
- Publishing apps automatically on install.
- More than one domain, or multi-level subdomains (those need a paid certificate).
- Managing routes and DNS records Athena didn't create.

## Platforms

Linux, macOS and Windows alike: it is calls to Cloudflare's API. Offered when the
`tunnel.cloudflare` capability is there and a **named** tunnel is configured with a
domain and an API token; otherwise the UI says which of these is missing.

## Design

- **Server:** `tunnel/cloudflare_api.py` (standard-library HTTP, like `tunnel/verify.py`);
  `tunnel/publish.py` keeps Cloudflare in line with the apps. Table
  `public_hostnames` (migration) with the ids of what Athena made. Routes, admin only: `getPublishing`,
  `setPublishing` (API token, allowed emails), `publishApp`, `unpublishApp`. The local
  address is the one Caddy already works out for each app (detected port or custom
  target); Caddy need not be on. Sync runs after publish, unpublish, app jobs (a port can
  change) and uninstall. Audit every publish and unpublish.
- **Cloudflare calls:** find the tunnel by its name, read its configuration, change only
  the rules for hostnames Athena published, keep the `http_status:404` catch-all last,
  and write it back. Create a proxied CNAME to `<tunnel id>.cfargotunnel.com`. A record
  or rule that already exists and isn't Athena's is an error, never overwritten.
- **Web:** an app's page and the app menu get "Public address" (subdomain field, open
  link, remove). Settings → Remote access gets the API token and allowed emails. Errors
  from Cloudflare are shown as they come.
- **Assistant / MCP:** none in this version.
- **Security:** the API token is stored encrypted like the tunnel token and never
  returned. Publishing puts an app on the internet without Athena's sign-in, so each
  publish is protected by Cloudflare Access (allowed emails) unless the admin turns that
  off for that app. The Access app is created **before** the route. If Access fails,
  nothing is published.
- **Dependencies:** none new.

API token permissions: Cloudflare Tunnel (edit), DNS (edit) and Zone (read) on the
domain, Access apps and policies (edit).

## Parts

1. Server: API client, sync, migration, routes, tests against a faked Cloudflare.
2. Web: settings fields, per-app public address, browser check against the fake.

## Acceptance checks

- Publish creates Access, route and record in that order; unpublish and uninstall remove
  all three; other rules in the tunnel survive.
- Refused: taken hostname, bad label, Athena's own hostname, app without a web port,
  missing token or permission, non-admin.
- A failure half way leaves nothing public.
- Real check by the maintainer with their domain (agents don't have the account).

## Open questions

- None. Decided: protect with Access by default; edit only Athena's own tunnel rules;
  Athena's own subdomain is added by hand.

## Round 2: set up from Athena (approved 2026-12-26)

Replaces these non-goals above: creating the tunnel, publishing automatically, multi-level
subdomains, and "Athena's own subdomain is added by hand".

- **Cloudflare only.** The settings and the "Public address" menu show only when Cloudflare is
  the selected provider.
- **Domain from a list** (`GET /api/publish/zones`, with the saved API token).
- **Base domain:** an optional name under the domain (`macos`), written `app-macos.example.com`,
  which Cloudflare's free certificate covers. The `app.macos.example.com` format was removed
  (2026-12-26): it needs the paid Advanced Certificate Manager. Addresses `publish all` made
  that way are replaced on the next sync; hand-made ones stay until removed.
- **Tunnel setup** (`POST /api/publish/tunnel`, a job): creates a remotely managed tunnel,
  stores its run token, gives Athena `athena.<base>` (rule and CNAME), and starts it. A tunnel
  with that name that Athena didn't make is refused. Athena's address is a `public_hostnames`
  row named `@athena`; a new one is made before the old one is removed, so nobody is locked out.
  No Access on it: Athena has its own sign-in.
- **Every app** (part 4): one switch, off by default, with a per-app opt-out. Protected by
  Access like a hand-published app; needs allowed emails unless protection is turned off.

Parts: 3. base domain, zone list, tunnel setup, Athena's address, Cloudflare-only UI (#503).
4. publish every app.

## Round 3: custom mappings (asked for 2026-12-26)

A subdomain for any local `http(s)://host:port`, not only an app's (a second port, a service
Athena doesn't run). Same Access protection, record and cleanup; kept until removed.

## Round 3 (asked for 2026-12-26)

- Athena's address works like an app's: `PUT /api/publish/athena` creates or renames it on the
  configured tunnel (also one made by hand, whose typed address was never created in Cloudflare;
  a record already leading to the tunnel is taken over). It can be protected and removed, except
  from a session on that address.
- Addresses can be edited (`PUT /api/publish/addresses/{hostname}`); a new name is made before
  the old one is removed.
- A tunnel already in the account can be chosen (`GET /api/publish/tunnels`, `existing: true`).
  Its other routes stay Athena's to leave alone, as before.
- `GET /api/publish/check` asks Cloudflare for each address's record and route; sync recreates a
  deleted record.
