# ttyx · Terminal Session Manager for AI Agents

[Website](https://ttyd.ink/) · [Documentation](https://ttyd.ink/docs) · [中文说明](README.zh-CN.md) · [Install](#install) · [Self-host a relay](#self-host-a-relay)

**Check on your AI agents from anywhere.** Start a task with Codex, Claude Code or another terminal agent. When you step away, open the same session on your phone to read live output, answer a prompt or take over the terminal.

ttyx keeps the agent running in tmux on your host. Enable remote access for a session and ttyd streams it to a browser through an outbound tunnel. The web interface follows your browser language, with English and Chinese available in the language menu.

[![Use a phone to answer a live terminal prompt](assets/demo/ttyx-en.jpg)](https://ttyd.ink/?lang=en&ref=github#demo)

## Install

The host app currently supports **macOS only** (Apple Silicon and Intel). You can view and control a session from a modern browser on your phone, tablet or computer.

Run the [official installer](https://ttyd.ink/install) on the host.

```bash
curl -fsSL https://ttyd.ink/install | bash
```

Run `ttyx work -r` in a local tab and scan the QR code with your phone. For viewing only, start with `ttyx work -r --read-only`. Remote input is blocked on the Mac. Use `--writable` to explicitly replace that link with an interactive one. Add `-q` to hide the QR. Keep the Mac awake and treat codes and links as secrets.

Core setup checks Bash, tmux, ttyd, qrencode and Python. Pass `bash -s -- --extras` in place of `bash` above for optional CLI tools and tmux plugins. The installer sends completion statistics only with `--share-install`. Use `ttyx stats off` to exclude this installation from hosted relay counts. [Privacy and metrics](https://ttyd.ink/docs#privacy)

```bash
ttyx work        # Start a local session or reattach to it
ttyx -ls         # List active sessions
ttyx work -r     # Enable browser access for work and print both links
```

Run the last command only when you want remote access. You can also use `ttyx work -r` directly to create a new session with remote access enabled.

To install from source on your Mac, run the same setup script from your checkout.

```bash
git clone https://github.com/xbsura/ttyx.git
cd ttyx
./install.sh
```

<details>
<summary>Installation screenshot, terminal selection and Tab completion</summary>

![ttyx setup checking Homebrew, dependencies, workspace, terminal tools and shell completion](assets/ttyx-install.png)

The installer sets up Homebrew dependencies, stores settings under `~/.ttyx` and enables Tab completion in new Bash and Zsh shells. To load it in an existing shell, run `source ~/.ttyx/config/completion.sh`. To leave shell startup files alone, use `curl -fsSL https://ttyd.ink/install | bash -s -- --no-completion`.

Upgrading from `cc-term` keeps the old command available and migrates `~/.cc-term` to `~/.ttyx`. Customized settings are preserved. Check adjacent `.dist` files for new defaults.

[Supported terminals](https://ttyd.ink/docs#terminals) include iTerm2, Terminal.app, Ghostty, WezTerm, kitty and Alacritty. Run `ttyx terminals` to check your Mac. Use `ttyx terminals -i` to install **all** missing third-party apps through Homebrew, or `ttyx --terminal kitty work` to choose an installed app for one session.

</details>

## Remote access with ttyd.ink

[ttyd.ink](https://ttyd.ink/) hosts the relay, browser session list, [Mac installer](https://ttyd.ink/install) and [user guide](https://ttyd.ink/docs). The Mac initiates the connection, so you can reach it from another network without forwarding a port on your router.

Keep the host awake while your agent works. After `ttyx work -r`, open the **session URL** to go straight to `work`, or the **aggregate URL** to switch between remote sessions. Inside a session with remote access enabled, run `ttyx -r` to display the existing links again. Re-running `ttyx work -r` replaces the session link and disconnects its viewers. **Outside tmux, bare `ttyx -r` enables remote access for all non-private sessions.**

```sh
ttyx work -r -u alex -p -   # Type the password at a hidden prompt
ttyx -f work                # Replace only the link to work
ttyx -f                     # Space to select, Enter to refresh, Esc to cancel
ttyx -f user                # Replace only the user’s aggregate link
```

The browser asks for the session username and password before it connects. You can also supply a password directly with `-p PASSWORD`, which can expose it in shell history and process listings. Refreshing a session link disconnects its viewers and invalidates the old address and browser grants. Your terminal and password stay intact. The aggregate link still lists the updated sessions. If it leaked, refresh it separately. A session literally named `user` can be refreshed with `ttyx -f -- user`.

> [!WARNING]
> Treat both URLs like passwords. A viewer can type commands as your local user. Keep links out of screenshots, issue reports and shared logs. [Remote access settings](https://ttyd.ink/docs#remote) cover additional password protection. Run `ttyx -server -stop` on the Mac to stop remote access to all its sessions without ending the local sessions.

![Browser session list with api selected and a seven-day token breakdown for Codex, Claude Code and Pi](assets/ttyx-sessions.png)

*The browser shows three example sessions. The selected session is running `ttyx token --days 7` with synthetic usage data.*

### Hosted plans

| [Plan](https://ttyd.ink/docs#plans) | Monthly price | Local sessions per Mac | Remote access |
| --- | ---: | ---: | ---: |
| Free | US$0 | 99 | 5 sessions |
| Pro | US$2.99 | 99 | 99 sessions |

Both plans support up to **99 local sessions per Mac**, even offline. Free works without signing in. Pro is billed monthly in US dollars as **TTYX Subscription** and renews until canceled. You can enable remote access for up to **5 sessions on Free** or **99 on Pro**. Signed-in Macs share the account’s remote access limit. Opening the same session in another browser uses no extra slot.

- `ttyx plan` shows the account and both limits. For example, `Local sessions 8/99 · Remote access 2/5` means two sessions have remote access enabled.
- `ttyx upgrade` opens [browser sign-in](https://ttyd.ink/docs#account) if needed, then Stripe Checkout. Use the same passkey to restore Pro on another Mac.
- `ttyx billing` opens the subscription portal for invoices, payment methods and cancellation. Signing out leaves both the subscription and existing remote links active.

## Self-host a relay

Run your own **private** relay for the Mac CLI and browsers you trust. The [Compose example](deploy/relay/compose.yaml) runs the Python relay and [Caddy](deploy/relay/Caddyfile) on a Linux server. Only Caddy publishes ports. It handles HTTPS and restricts access to the source addresses you specify. The hosted account and billing services stay separate.

**1. Prepare the server.** Install [Docker Engine with Compose](https://docs.docker.com/compose/install/linux/). Point a DNS record such as `relay.example.com` at the server. Allow inbound TCP 80 and 443 for [automatic HTTPS](https://caddyserver.com/docs/automatic-https). Keep port 9999 private.

**2. Start the relay.** On the server, replace the sample domain and addresses below. Use the **public egress IPs of your Mac and viewing devices**, or their trusted VPN exit IP. The example addresses are placeholders.

```bash
git clone https://github.com/xbsura/ttyx.git
cd ttyx/deploy/relay

cat > .env <<'EOF'
TTYX_DOMAIN=relay.example.com
TTYX_ALLOWED_IPS="203.0.113.10/32 198.51.100.42/32"
EOF

docker compose config --quiet
docker compose up -d
docker compose ps
```

**3. Connect from your Mac.** After the relay is healthy and Caddy has obtained a certificate, run these commands from an allowed network. Use the same domain in both commands.

```bash
curl -fsS https://relay.example.com/    # Expected response: ttyx relay
CC_PROXY_HOST=relay.example.com CC_PROXY_PORT=443 ttyx work -r
```

Open the printed session URL from an allowed browser. Verify the hostname before sharing any terminal input. The environment overrides apply to that invocation only. Future remote sessions use ttyd.ink unless you supply the overrides again.

See the [operator guide](deploy/README.md) for IP changes, logs, upgrades, backups and shutdown. The relay is intended for a **single trust group**. Never allow the whole internet to register sessions.

## Command reference

| Command | What it does |
| --- | --- |
| `ttyx` · `ttyx work` | Open the default session or resume a named one |
| `ttyx -ls` · `ttyx -delete work` | List sessions or end one and disable its remote access |
| `ttyx save` · `ttyx show` · `ttyx recover` | Save, inspect or restore a window and pane layout |
| `ttyx token` · `ttyx token --days 7` | Show today’s usage or a daily table and trend chart |
| `ttyx token --days 7 --json` | Export exact per-agent and daily counts |
| `ttyx login` · `ttyx whoami` · `ttyx logout` | Sign in, check your account or sign out |
| `ttyx devices` · `ttyx devices --revoke ID` | List devices or sign one out of the account |
| `ttyx -h` · `ttyx -hh` | Show common commands or the full reference |

Run any installed CLI inside a session. The [token report](https://ttyd.ink/docs#tokens) reads supported Codex, Claude Code and Pi logs locally. It separates fresh input, output, cache reads and cache writes. The report can only count what those logs record.

<details>
<summary>Shell tools and customization</summary>

The setup includes Vim, bat (`cat`), btop (`top`), duf (`df`), tig (`gl`), lazygit (`lg`) and tmux. Use `Ctrl+A` as the tmux prefix. See [keyboard shortcuts](https://ttyd.ink/docs#keyboard) and [terminal colors](https://ttyd.ink/docs#colors) for profile selection, light and dark themes and remote font size.

</details>

[Security notes](SECURITY.md) · [CLI reference](https://ttyd.ink/docs#cli-ref) · [Uninstall](https://ttyd.ink/docs#uninstall)

## License

Copyright © 2026 xbsura. ttyx is released under the [MIT License](LICENSE).

You may use, modify, distribute, sublicense and sell copies of ttyx, including in commercial projects. Keep the copyright and permission notices in all copies or substantial portions of the software. The software is provided “as is”, without warranty. See [LICENSE](LICENSE) for the full terms and limitation of liability.

You can [run your own relay](#self-host-a-relay) without a subscription. The Free and Pro plans above describe the hosted service at [ttyd.ink](https://ttyd.ink/). Third-party components retain their own licenses, including the [Space Grotesk font](config/homepage/index.html) under the SIL Open Font License 1.1.
