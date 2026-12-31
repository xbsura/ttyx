# Security

This document describes the security mechanisms used in ttyx's remote access system.

## Session Registration Authentication

Every client obtains an `agg_key` / `agg_secret` credential pair from the proxy server on first connection (`POST /api/agg/new`). All subsequent session registrations (`POST /api/register`) require a valid `agg_key`/`agg_secret` pair. Invalid credentials return `403 Forbidden`.

The proxy server optionally accepts a `--token` flag at startup. When set, the `POST /api/agg/new` endpoint requires this server token before issuing new credentials, restricting who can register sessions.

## Session and directory links

New clients request a random viewer URL independent of the tunnel credential. The aggregate URL lists all current links for this installation. Treat both as private. An unprotected terminal accepts commands from anyone with its link.

The relay requires the installation key and secret for `POST /api/links`. Running `ttyx -f work` invalidates that session URL and its browser grants and closes its viewer connections. Running `ttyx -f user` changes the directory URL without changing individual links, the account or the subscription. Rotate both if both were exposed. Older clients retain their existing URLs until rotation. Upgrade both ends before enabling password protection.

## Optional session password

Use `ttyx work -r -u alex -p -` to enter a password without echoing it. A literal `-p PASSWORD` can expose the password through the process list and shell history. Set a unique password for each session. Use HTTPS outside loopback.

The relay presents a same-origin HTML form. It verifies the username and password using a randomly salted PBKDF2-HMAC-SHA256 digest with 600,000 iterations. The relay retains the verifier and a keyed tag for grouping attempts. It does not persist the submitted password. Successful logins receive an eight-hour, path-scoped HttpOnly cookie with SameSite=Strict and Secure over HTTPS. The grant is tied to the viewer IP and session link and is checked before forwarding HTTP or WebSocket traffic. A relay restart clears browser grants.

## Viewing without input

With `ttyx work -r --read-only`, ttyd runs without writable mode and the attached tmux client is read-only. The browser hides input controls. Output and scrollback can still contain secrets. Display links from a separate local terminal and never share the aggregate address. Changing modes rotates the session link. Hosted TLS terminates at the relay.

The hosted relay keeps up to 90 days of daily pseudonymous registration and successful connection events for retention estimates. Run `ttyx stats off` to remove this installation’s events and retain an exclusion tag. Self-hosted deployments do not send events to ttyd.ink. See [privacy settings](https://ttyd.ink/docs#privacy).

## Attempt limits

The relay counts requests in a rolling 24-hour window. After 100 requests for nonexistent viewer links from an IP, even valid session and directory links return the same 404. Each IP can submit credentials ten times per configured password, including successful checks. Reusing a password across sessions shares that budget. Changing the username or refreshing a link does not reset it. Reloading with a valid grant requires no password check.

At either threshold, the corresponding block lasts 24 hours from that attempt. Later blocked requests do not extend it. Blocked logins skip password verification and return the ordinary failure response. The browser receives no attempt counters. Addresses are normalized and stored as keyed tags. The edge proxy must overwrite untrusted forwarding headers and the relay must only trust the configured edge.

## Transport Encryption

The default cloud proxy (ttyd.ink) uses HTTPS/WSS on port 443. All data, including URL tokens, is encrypted in the TLS channel. Self-hosted deployments should configure Nginx with Let's Encrypt SSL.

## WebSocket Tunnel

For remote access through NAT, `cc-tunnel-client.py` establishes a persistent WebSocket control channel to the proxy server. When a browser connects:

1. The proxy signals the tunnel client via the control channel with a random `conn_id` (128-bit hex).
2. The tunnel client opens a data channel at `/api/tunnel/data/<conn_id>`.
3. The proxy bridges the browser's WebSocket to the data channel as a raw byte relay.
4. Data channels expire after 10 seconds if unclaimed.

## Relay state

Live tunnels re-register after a restart. Back up `access.sqlite` and `access.key` together. They preserve public aliases, password verifiers and rate limits across restarts. Group credentials persist in the relay state directory and the local installation's run directory. Protect the group secret like a password. It authorizes mapping registration. Billing also requires a signed-in device token. A terminal viewer can act as your local user, so keep terminal links private.

## Subscription data

The CLI saves a revocable, device-specific session in `~/.ttyx/run/account.json` with owner-only permissions. Signing out or revoking a device ends billing access. Disable remote access separately. Anyone with an interactive terminal can act as the local user and may read their files.

The relay stores account identifiers, passkey public keys, device names, session token hashes, Stripe customer references, event IDs and entitlement dates in SQLite. Stripe secrets are loaded only on the relay. The CLI opens Stripe in the local browser and never handles card data. See [operator setup](deploy/STRIPE.md).
