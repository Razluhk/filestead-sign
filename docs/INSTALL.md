# Installation on a Plesk server

This guide installs Filestead Sign next to a Nextcloud that lives in a Plesk
subscription. It assumes the standard Plesk layout: Nextcloud served by the
subscription's Apache/nginx vHost and PHP-FPM pool, Filestead Sign running as a
Docker container on the same host.

Everything except the Plesk-specific paths and the `occ` invocation is
verified; the Plesk paths follow Plesk's standard layout and are the one part
you must confirm against your own server before pasting.

## Topology, and why Filestead Sign needs no vHost of its own

Filestead Sign is a Nextcloud ExApp. Every request, including the ones from
external signers who have no Nextcloud account, arrives at the existing
Nextcloud domain and is forwarded by the AppAPI proxy:

```
browser ──► Plesk nginx/Apache ──► Nextcloud (PHP-FPM) ──► AppAPI proxy
                                                              │
                                          127.0.0.1:23000 ◄───┘
                                          Filestead Sign container
```

Invitation mails link to
`https://<your-nextcloud-domain>/index.php/apps/app_api/proxy/filestead_sign/s/<token>`.
`delivery.py` even rejects a `FILESTEAD_SIGN_PUBLIC_BASE_URL` that carries a path,
so there is no way to route public traffic around Nextcloud by accident.

What follows from that:

- No extra Plesk domain, subdomain, vHost, or TLS certificate for Filestead Sign.
- No "Additional nginx directives" for proxying. The one nginx setting worth
  checking is `client_max_body_size`, because PDF uploads pass through the
  Plesk front end (Plesk: Apache & nginx Settings for the subscription).
- The container port is never published to the internet. It listens on
  loopback only, and only Nextcloud talks to it.

## Prerequisites

- Plesk host with root or sudo shell access
- Docker Engine on the host. The Plesk Docker extension is optional; these
  instructions use the CLI, which the extension does not interfere with
- Nextcloud (34.x verified) in a Plesk subscription, with the bundled
  `app_api` app available
- The subscription's system user, document root, and PHP interpreter path
- An SMTP account for outbound invitation mail

Note on who may run Docker: anyone in the `docker` group is effectively root
on the host. On a shared Plesk box, keep that group as small as it already is
and do not hand it to subscription users.

## 0. The five values every command below needs

Fill these in once and keep the shell open. `SYSUSER` and `NCROOT` come from
the subscription, `PHPBIN` from the PHP handler the subscription uses (Plesk:
PHP Settings). The system `php` on a Plesk host is usually not the interpreter
Nextcloud runs on, and using it writes config files with the wrong owner.

```bash
DOMAIN=cloud.example.org
SYSUSER=cloudadmin
NCROOT=/var/www/vhosts/$DOMAIN/httpdocs
PHPBIN=/opt/plesk/php/8.3/bin/php
NCURL=https://$DOMAIN
```

A convenience wrapper for the rest of this guide:

```bash
occ() { sudo -u "$SYSUSER" "$PHPBIN" "$NCROOT/occ" "$@"; }
occ status
```

If `occ status` does not print `installed: true`, stop here and fix the path
or the interpreter. Every later step depends on it.

## 1. Build the image

On the host, from a checkout of this repository:

```bash
docker build -t filestead_sign:0.3.22 .
```

The multi-stage build compiles the SPA (node) and bakes it into the Python
runtime image together with all dependencies. Nothing is downloaded at
runtime, which is the exact failure mode that breaks other signing apps in
hardened environments.

If you would rather not build on the production host, build elsewhere and
carry the image over:

```bash
docker save filestead_sign:0.3.22 | gzip > filestead-sign-0.3.22.tar.gz
# copy the file to the server, then:
gunzip -c filestead-sign-0.3.22.tar.gz | docker load
```

## 2. Configure the container

Put the settings in a root-owned env file rather than on the command line, so
the SMTP password and the app secret stay out of your shell history and out of
`ps`. They remain visible in `docker inspect`, which is unavoidable and does
not matter, because reading it already requires Docker access.

```bash
sudo install -d -m 0700 /etc/filestead_sign
sudo tee /etc/filestead_sign/app.env >/dev/null <<'EOF'
APP_SECRET=<a-long-random-secret-you-generate-once>
NEXTCLOUD_URL=http://host.docker.internal
FILESTEAD_SIGN_PUBLIC_BASE_URL=https://cloud.example.org
FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=0
FILESTEAD_SIGN_TRUST_FORWARDED_FOR=0
FILESTEAD_SIGN_DISPLAY_TIMEZONE=Europe/Berlin
FILESTEAD_SIGN_SMTP_HOST=smtp.example.org
FILESTEAD_SIGN_SMTP_PORT=587
FILESTEAD_SIGN_SMTP_SECURITY=starttls
FILESTEAD_SIGN_SMTP_FROM=filestead_sign@example.org
FILESTEAD_SIGN_SMTP_USERNAME=<smtp-user>
FILESTEAD_SIGN_SMTP_PASSWORD=<smtp-password>
EOF
sudo chmod 0600 /etc/filestead_sign/app.env
```

Generate the secret with `openssl rand -hex 32`. Write it down before you use
it: the same value goes into the AppAPI registration in step 4, and if the two
ever disagree, every request fails authentication.

### `NEXTCLOUD_URL`: the return path is the part that bites

Inside the container, `127.0.0.1` is the container. Two ways to let Filestead Sign
reach Nextcloud back:

1. **Through the host gateway** (used above, recommended). Start the container
   with `--add-host=host.docker.internal:host-gateway` and add the Docker
   bridge address to Nextcloud's trusted domains:
   ```bash
   occ config:system:set trusted_domains 3 --value=host.docker.internal
   ```
   Plain HTTP over the loopback interface is fine here; this traffic never
   leaves the machine.
2. **Through the public domain**, `NEXTCLOUD_URL=https://cloud.example.org`.
   Simpler to write, but it only works if the server can resolve and reach its
   own public name (hairpin NAT or split DNS), and Plesk's fail2ban must not
   treat the resulting burst of self-requests as an attack.

## 3. Run the container

```bash
docker run -d --name filestead-sign-app \
  --restart unless-stopped \
  -p 127.0.0.1:23000:23000 \
  --add-host=host.docker.internal:host-gateway \
  --env-file /etc/filestead_sign/app.env \
  -v filestead_sign_data:/data \
  filestead_sign:0.3.22
docker logs --tail 20 filestead-sign-app
```

The `127.0.0.1:` prefix on the port mapping is not cosmetic. Plain
`-p 23000:23000` publishes the ExApp API to the whole internet, with
`APP_SECRET` as the only thing between an attacker and every envelope on the
system. Docker also writes its own iptables rules, which bypass the Plesk
firewall extension, so a published port stays open even when the Plesk
firewall says it is closed.

Notes:

- `/data` holds the SQLite database, the app CA, and the external verification
  HMAC secret - persist and back it up. Use a NAMED volume (as above). Do not
  bind-mount it into the subscription's document root: everything under
  `/var/www/vhosts/<domain>` is reachable by the subscription's FTP and file
  manager users, and the CA private key must not be. Bind mounts are also a
  known SQLite WAL hazard when a host process holds the database open while
  the container writes.
- Back up `/data/ca` as one indivisible set. If `ca.pem`, `ca_key.pem`,
  `signer.p12`, or `passphrase` is missing, damaged, or inconsistent with the
  other files, startup fails closed instead of silently creating a new trust
  root that would invalidate the existing signing history. Restore the complete
  set from backup before restarting. The same check rejects certificate-role,
  key-usage, key-identifier, validity-containment, and unsupported critical
  extension mismatches that would produce signatures the configured validator
  cannot trust.
- Filestead Sign renews the active app signer under the unchanged CA during the last
  30 days of its validity. The CA certificate and private key are never rotated
  automatically. Monitor their validity and plan trust-root migration before
  the CA expires; PAdES B-B alone is not long-term validation evidence.
- **Client evidence is opt-in.** `FILESTEAD_SIGN_CAPTURE_CLIENT_EVIDENCE=0` is
  the default: signature rows do not store client IP or User-Agent. Set it
  to `1` only after documenting purpose, lawful basis, necessity, access,
  and retention. Opt-in stores the client IP plus a User-Agent truncated to
  512 characters.
- **Proxy topology / client IP.** Filestead Sign uses the direct peer address for
  rate limiting and, if enabled, evidence. In this topology that peer is
  always the Docker gateway, because every request arrives through the AppAPI
  proxy: rate limits then apply per gateway instead of per client.
  `X-Forwarded-For` is client-forgeable, so `FILESTEAD_SIGN_TRUST_FORWARDED_FOR=1`
  is only safe once you have confirmed that your Nextcloud front end
  overwrites that header rather than passing it through, and that Nextcloud's
  own `trusted_proxies` is configured for the Plesk front end. If you have not
  confirmed it, leave the value at `0` and accept the coarser rate limiting.
  Never enable it on a directly reachable port.
- **Date fields are printed in the signer's local time.** The browser sends
  its IANA zone with the signing request, so a `date` field shows the day the
  signer is actually living: the server runs on UTC, and someone signing
  after 22:00 German time would otherwise get the previous day's date onto a
  contract. `FILESTEAD_SIGN_DISPLAY_TIMEZONE` (default `Europe/Berlin`) is the
  fallback when no zone arrives, and a zone this server does not know falls
  back to it in turn, with UTC as the last resort. None of this touches the
  evidence: the PAdES signing time, `signature.signed_at` and the completion
  proof stay in UTC. The reported zone is used to render the date and then
  discarded - it is a weak location signal and is stored nowhere.
- One document per envelope, one container per database (SQLite + the
  signing claim assume a single writer). Do not scale this to a second
  container or a second Plesk node. See SCALING.md.
- `APP_ID` and `APP_VERSION` default from the packaged version; only set
  them to override.
- External signing requires SMTP. `FILESTEAD_SIGN_PUBLIC_BASE_URL` is the public
  origin only (for example `https://cloud.example.org`), without the AppAPI
  path, credentials, query, or fragment; an optional port must be in the valid
  range 1-65535. `FILESTEAD_SIGN_SMTP_SECURITY` accepts `starttls`, `ssl`, or `none`.
  Omit both username and password only when the SMTP server needs no login.
  Filestead Sign sends invitation, verification-code, reminder, and completion
  messages. A missing or invalid mail configuration makes external e-mail
  verification unavailable. `FILESTEAD_SIGN_SMTP_FROM` and external signer
  addresses must each be one plain mailbox, without a display name, comment,
  or multiple-recipient syntax.
- If the mail leaves through Plesk's own mail server, remember that the
  container is not a subscription: it authenticates to SMTP like any external
  client, so the sender address needs a real mailbox or an explicit relay
  permission.

### Optional private DSGVO helper

Build the helper from the separate `dsvgo-konform` repository and attach both
containers to the same private Docker network. Do not publish the helper port:

```bash
docker build -f Dockerfile.helper -t dsvgo-helper:1.0.0 .
docker network create filestead-sign-internal   # once, if it does not exist
docker run -d --name dsvgo-helper --restart unless-stopped \
  --network filestead-sign-internal \
  dsvgo-helper:1.0.0
docker network connect filestead-sign-internal filestead-sign-app
```

Filestead Sign defaults to `http://dsvgo-helper:23150`. Override this only for an
operator-controlled internal endpoint, by adding to the env file:

```
DSVGO_HELPER_URL=http://dsvgo-helper:23150
DSVGO_HELPER_TIMEOUT=10
```

The helper URL must use HTTP(S) without credentials, query, or fragment. A
path prefix is allowed. The timeout must be finite, greater than zero, and at
most 30 seconds; invalid configuration fails closed without sending PDF text.

The optional check is disabled by absence rather than by a feature flag: if
the helper is not reachable, the check returns a safe 503 while upload and
signing remain available. The helper receives extracted document text, so its
network must remain private and its access must not be exposed through a host
port or a Plesk proxy rule.

### Privacy and security deployment checklist

- Publish public signing links only through HTTPS. On Plesk that means the
  subscription's certificate plus a permanent HTTP-to-HTTPS redirect. Keep the
  ExApp port on loopback as shown above.
- Treat `/s/<token>` as a password-bearing path. It appears in the Plesk
  access logs of the Nextcloud vHost. Configure Nextcloud, the Plesk front
  end, the container, support, and monitoring logs to redact the token and
  apply an appropriate log-retention policy. Hashing the token in SQLite does
  not protect request logs. Plesk keeps and rotates vHost logs on its own
  schedule (Logs settings per subscription); set it deliberately.
- Verify that public responses preserve `Cache-Control: no-store`,
  `Pragma: no-cache`, `Referrer-Policy: no-referrer`, and
  `X-Robots-Tag: noindex, nofollow, noarchive` through every proxy layer,
  Plesk's nginx included.
- Configure an approved SMTP service and document the invitation,
  verification-code, reminder, and completion-message data flow. External
  signer e-mail addresses are required and are disclosed to that SMTP
  service during delivery.
- If the DSGVO helper is deployed, keep it on the private container network,
  publish no helper port, and verify that image-only pages are shown as
  incomplete rather than silently accepted.
- Prepare the controller's Article 13/14 notice and deliver it no later than
  the applicable collection/communication point. Filestead Sign does not know the
  controller identity, DPO contact, lawful basis, or retention criteria.
- Configure owner retention periods for drafts and terminal envelopes, decide
  whether automatic purge is appropriate, and use per-envelope holds where a
  legal or contractual duty overrides the general period. Separately define
  expiry for optional evidence, logs, Nextcloud trash and versions, snapshots,
  and backups; Filestead Sign cannot purge those operator-managed layers.
- Document the operator procedure for access, restriction, rectification,
  export, and erasure requests. The owner-only JSON export is a controller
  aid; the product has no external self-service export or coordinated delete
  workflow.

## 4. Register the app with AppAPI

Two `occ` calls, both through the wrapper from step 0.

First the deploy daemon. Nextcloud runs directly on the host here, so the
address it uses to reach the container is loopback, not `host.docker.internal`
(that name only exists inside containers):

```bash
occ app:enable app_api
occ app_api:daemon:register manual_install "Manual install" \
    manual-install http 127.0.0.1:23000 "$NCURL"
```

Then the app itself. `secret` must be the `APP_SECRET` from the env file and
`version` must match the image tag:

```bash
SECRET=$(sudo sed -n 's/^APP_SECRET=//p' /etc/filestead_sign/app.env)
occ app_api:app:register filestead_sign manual_install --wait-finish --json-info \
'{"id":"filestead_sign","name":"Filestead Sign","daemon_config_name":"manual_install",
"version":"0.3.22","secret":"'"$SECRET"'","port":23000,
"routes":[
{"url":"^/?s/.*","verb":"GET,POST","access_level":0,"headers_to_exclude":[],"bruteforce_protection":[401,404,410,429]},
{"url":"^/?(js|css|assets|img)/.*","verb":"GET","access_level":0,"headers_to_exclude":[]},
{"url":".*","verb":"GET,POST,PUT,DELETE","access_level":1,"headers_to_exclude":[]}]}'
occ app_api:app:list
```

Three things this payload gets right, each of which has already cost a
debugging session:

- `routes` MUST be declared, otherwise the proxy answers 404 for everything.
- `access_level` MUST be numeric (0=PUBLIC, 1=USER, 2=ADMIN) - the string
  form from the info.xml docs crashes the proxy with a 500 on NC 34.
- Order matters. The public routes must be matched before the catch-all USER
  rule: `s/*` is token-protected, and the static bundle and assets must be
  public too, so the standalone signing page can load without a Nextcloud
  session.

This payload is the registration; there is no script that hides it. Keep it
with your deployment notes, because an update repeats it.

## 5. Verify the installation

Infrastructure:

```bash
docker ps --filter name=filestead-sign-app          # Up, not Restarting
curl -sf http://127.0.0.1:23000/heartbeat && echo OK
occ app_api:app:list                           # filestead_sign present and enabled
curl -sI https://$DOMAIN/index.php/apps/app_api/proxy/filestead_sign/s/does-not-exist
```

The last call must answer through Nextcloud (404 or 410, not a connection
error and not a Plesk error page). That single response proves the whole chain:
Plesk front end, Nextcloud, AppAPI proxy, container.

End-to-end by hand, in the browser: open Nextcloud, Filestead Sign appears in the
top menu; create an envelope, upload a PDF, place a field, send, sign from the
inbox; the signed PDF appears next to the original in your files and the
validation panel reports it as valid. Then send one envelope to an external
address you control and complete it through the mailed link, which is the only
way to prove SMTP, the public route, and the token flow together.

Also verify the privacy boundaries:

1. A non-owner cannot list, open, or download an assigned draft.
2. An internal signer cannot see another signer's contact fields.
3. Creating an external signer without an e-mail address is rejected, and a
   configured test recipient receives an invitation and verification code.
4. A public token becomes unusable after sign, decline, owner void, or link
   rotation as applicable.
5. Public HTML, JSON, PDF, and error responses retain the privacy headers
   listed above.
6. With client evidence disabled, new signature rows have null `ip` and
   `user_agent` values.

## Backups

Plesk's own backup covers the subscription, which means it covers Nextcloud
and misses Filestead Sign entirely: the Docker volume is outside every Plesk
backup scope. Back it up separately, and treat `/data/ca` as the part you
cannot recreate.

```bash
docker run --rm -v filestead_sign_data:/data:ro -v /var/backup:/out alpine \
  tar czf /out/filestead-sign-data-$(date +%F).tar.gz -C /data .
```

Take it with the container stopped, or accept that a hot copy of a SQLite WAL
database may need recovery on restore. Store `/etc/filestead_sign/app.env`
alongside it, with the same care as the volume: it holds the app secret.

## Updating

New bundle hashes defeat all static caches, and AppAPI caches the previous
image's bundle names, so an update is three steps, not one:

```bash
docker build -t filestead_sign:<new-version> .
docker stop filestead-sign-app && docker rename filestead-sign-app filestead-sign-rollback
docker run -d --name filestead-sign-app \
  --restart unless-stopped \
  -p 127.0.0.1:23000:23000 \
  --add-host=host.docker.internal:host-gateway \
  --env-file /etc/filestead_sign/app.env \
  -v filestead_sign_data:/data \
  filestead_sign:<new-version>
occ app_api:app:disable filestead_sign && occ app_api:app:enable filestead_sign
```

Keep the renamed old container until the new one has served a signature, then
`docker rm filestead-sign-rollback`. If the new one fails to start, `docker rm -f
filestead-sign-app`, rename the rollback back, and start it.

Because the registration in step 4 carries the version, an update that changes
it needs the register call repeated as well: `occ app_api:app:unregister
filestead_sign` followed by the register command with the new version number.

## Development

Building the image and running the test suites is described in the
[README](../README.md). There is no packaged development environment in this
repository; the guide above is the supported way to run Filestead Sign.
