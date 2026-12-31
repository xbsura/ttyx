# ttyx account setup

The public relay uses passkeys. Install `webauthn==2.8.0` in the relay's Python environment. Set `TTYX_HOSTED=1` and `TTYX_PUBLIC_ORIGIN=https://ttyd.ink` for production. Serve `config/homepage/login.html` through the Python relay at `/login` so each page gets a fresh CSP nonce. Forward `/api/auth/` and keep the proxy private behind HTTPS. Use a trusted reverse proxy that replaces X-Forwarded-For with the client address. Keep a single relay process for pending approvals and live tunnels.

Installations retain independent remote links. The same sign-in identity can pair with several installations. A device must prove both its installation secret and its session token to open Checkout or the customer portal. Only the token hash is stored in the relay database. A pairing code is single-use, valid for five minutes and limited to five guesses. Device sessions expire after 90 days. Keep the original passkey in a synced password manager. A different sign-in method creates a separate identity.

## Optional providers

The service on ttyd.ink reads `/etc/ttyx/login.env` via systemd. Run the helper in a private SSH terminal. Inputs are hidden. Each run configures one provider and restarts the relay. Never put production secrets in Git or the installer.

```bash
ssh -t root@relay.example.com 'python3 /opt/cc-term/deploy/setup-login.py github'
ssh -t root@relay.example.com 'python3 /opt/cc-term/deploy/setup-login.py google'
ssh -t root@relay.example.com 'python3 /opt/cc-term/deploy/setup-login.py smtp'
```

- Register a [GitHub OAuth app](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app) with callback `https://ttyd.ink/login`. Provide the client ID and secret. Sign-in uses the stable numeric GitHub user ID.
- Register a [Google web application](https://developers.google.com/identity/protocols/oauth2/web-server) with the exact same redirect URI. Provide its client ID and secret. The relay verifies a Google subject and verified email via UserInfo.
- For email codes provide SMTP host, port, authorized sender, username and password. Use port 465 for implicit TLS or a STARTTLS port such as 587. Use a sender authorized for transactional mail.

Only configured providers appear on the pairing page. Sign in with the original provider on each Mac. The server deliberately keeps accounts from different providers separate, even if they have the same email address.

## Rollout

Back up `billing-live.sqlite` and `agg_keys.json` together. On first sign-in, a legacy billing record moves to the verified user ID in one SQLite transaction. The Stripe Customer ID stays unchanged. If two billing records conflict, resolve them manually before attempting another checkout. Users should sign in first on the original paying Mac.

Use a separate test relay and test keys to check login, checkout, renewal and cancellation. Verify that `ttyx devices --revoke ID` returns the other installation to Free without disabling existing remote links. A user who loses every copy of a passkey cannot self-recover that account.
