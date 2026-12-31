# Run a private ttyx relay

The [quick start](../README.md#self-host-a-relay) uses [Docker Compose](relay/compose.yaml) and [Caddy](relay/Caddyfile). This guide covers day-to-day operation. Run the Compose commands from `deploy/relay` in the cloned repository.

```text
Mac with tmux + ttyd  ── outbound tunnel ──┐
                                          ├── Caddy :443 ── Python relay :9999
Phone or browser      ── HTTPS / WSS ──────┘                  (internal only)
```

The browser controls a process running on your Mac. The relay terminates TLS and forwards terminal traffic. Use a server you trust. Keep the Mac awake. You do not need tmux, ttyd, a Mac login, a Stripe account or a copy of your projects on the Linux host.

## Before going live

- Use a dedicated hostname with DNS pointing directly to the server. If you publish an AAAA record, make sure the IPv6 address reaches the same host. Caddy uses TCP 80 and 443 for [automatic HTTPS](https://caddyserver.com/docs/automatic-https).
- Put only trusted source addresses in `TTYX_ALLOWED_IPS`. Use a quoted, space-separated list of IPv4 or IPv6 addresses or CIDRs. The allowlist covers both registration and browsing. Anyone on an allowed network shares the same trust boundary. Use a private VPN exit if a shared office or mobile carrier address is too broad.
- This configuration checks the [direct peer IP](https://caddyserver.com/docs/caddyfile/matchers#remote-ip). Avoid a CDN or another reverse proxy in front of it. A proxy can make every request appear to come from one allowed address.
- Keep `.env` private. Do not publish port 9999, enable public access to the registration API or record full URLs in logs. A session link grants access to a terminal. A directory link can reveal other session links.
- Use the current [Mac client](https://ttyd.ink/install). The self-hosted relay serves tunnels and a browser session directory. It has no hosted checkout or account portal.

## Check the deployment

```bash
docker compose ps
docker compose logs --tail=50 caddy
docker compose logs --tail=50 relay
```

The relay should report `healthy`. From an allowed Mac, `curl -fsS https://relay.example.com/` should print `ttyx relay`. This verifies the HTTPS entry point. Next, verify the tunnel itself.

```bash
export CC_PROXY_HOST=relay.example.com
export CC_PROXY_PORT=443
ttyx demo -r
```

Use a fresh session name. Open the printed session URL and type `pwd` to check the shell. Open the aggregate URL to see the session list. A browser outside the allowlist should receive HTTP 403. Do not paste either URL into a public issue.

To switch new remote sessions back to [ttyd.ink](https://ttyd.ink/), run `unset CC_PROXY_HOST CC_PROXY_PORT`. This leaves existing tunnels running. To close only the demo session and disable its remote access, run `ttyx -delete demo` on the Mac. `ttyx -server -stop` stops remote access for **all** sessions on that Mac.

## Operations

| Task | Action |
| --- | --- |
| Change the hostname or trusted addresses | Edit `.env`, then run `docker compose up -d` to recreate affected containers. |
| Update | From a clean checkout run `git pull --ff-only`, `docker compose pull`, then `docker compose up -d --force-recreate`. The Python process must restart to load changed files. |
| Stop and keep data | Run `docker compose down`. Restart with `docker compose up -d`. |
| Back up | Protect the named volumes for `relay_state`, `caddy_data` and `caddy_config`. Keep an encrypted copy of the Mac’s `~/.ttyx/run/agg_credentials.json` separately. |

The relay stores group credentials, `access.sqlite` and `access.key` under `/state`. Back these files up together to preserve refreshed links, password protection and attempt limits. Keep the relay port private. Set `TTYX_TRUST_PROXY=1` only behind a trusted proxy that supplies the actual client IP and scheme. The supplied Compose configuration does this for Caddy.

After updating the relay, install the latest client. Use `ttyx demo -r -u alex -p -` to require a password, `ttyx -f demo` to replace just that link and `ttyx -f user` to replace the directory URL. Keep the same `CC_PROXY_HOST` and `CC_PROXY_PORT` for all three commands. See [session access controls](../SECURITY.md).

Caddy stores certificates and private keys under `/data`. Live tunnels reconnect after a restart while the Mac is online. Avoid `docker compose down -v` unless you intend to erase the volumes.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| HTTP 403 | Confirm the actual IPv4 or IPv6 egress address of both devices. Reapply the Compose configuration after editing `.env`. |
| Certificate error | Check DNS, TCP 80 and 443, Caddy logs and any service already occupying those ports. |
| A link shows ttyd.ink | Set the hostname without a scheme or path. Run the command in the shell with the overrides, using a fresh session name. |
| The link loads but the terminal stays blank | Keep the host awake. Check the relay logs and ensure intermediaries pass WebSocket and tunnel upgrades. |
| Port 9999 is unreachable from the internet | This is expected. The browser and Mac connect to Caddy on port 443. |

The other deployment scripts in this directory predate this Compose setup. Review their hardcoded domains and service paths before using them on a server.

## Hosted usage report

The supplied private Compose relay leaves metrics disabled. Only the hosted service initializes the metrics database. The operator can read aggregate results locally with the service account and this command.

```sh
python3 -B bin/ttyx_metrics.py --data-dir /var/lib/cc-term --days 7
```

Page views, demo starts, copies and opt-in install reports are separate counts. They cannot establish a person's identity or a conversion rate. Registrations and accepted browser terminal sockets are deduplicated per installation and UTC day. Phone is a subset inferred from the browser user agent. D1 and D7 are days after the first observed connection in the 90-day window and only count completed UTC days. Unexpired live entitlements are counted separately from activity. The relay has no public reporting endpoint.

The hosted homepage serves the files in `assets/demo/` at `/demo/` using the static rule in `nginx.conf`. These files are excluded from the shell installer.
