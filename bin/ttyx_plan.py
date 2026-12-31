"""Local session admission and authenticated relay requests for ttyx."""
from contextlib import contextmanager
import fcntl
import http.client
import json
import os
from pathlib import Path
import platform
import time
import signal
import subprocess
import sys
import tempfile
from urllib.parse import urlparse

from ttyx_billing import OFFER, SUBSCRIPTION_NAME

HOME = Path.home() / ".ttyx"
RUN = HOME / "run"
LOCAL_SESSION_LIMIT = 99
FREE_REMOTE_LIMIT = 5


@contextmanager
def locked(name):
    RUN.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (RUN / (name + ".lock")).open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def relay(path, args=None):
    host = os.environ.get("CC_PROXY_HOST") or "ttyd.ink"
    port = int(os.environ.get("CC_PROXY_PORT") or 443)
    if port == 443:
        conn = http.client.HTTPSConnection(host, port, timeout=40 if path.endswith(("/checkout","/portal")) else 6)
    else:
        if path.startswith(("/api/billing/", "/api/auth/")) and host not in ("localhost", "127.0.0.1"):
            raise RuntimeError("Account access requires an HTTPS relay.")
        conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("POST", path, json.dumps(args or {}), {"Content-Type":"application/json"})
        response = conn.getresponse()
        data = json.loads(response.read())
        if response.status != 200:
            raise RuntimeError(data.get("error", "Relay rejected the request."))
        return data
    finally:
        conn.close()


def credentials(create=False, refresh=False):
    path = RUN / "agg_credentials.json"
    host = (os.getenv("CC_PROXY_HOST") or "ttyd.ink") + ":" + (os.getenv("CC_PROXY_PORT") or "443")
    with locked("credentials"):
        records = json.loads(path.read_text()) if path.exists() else {}
        saved = records.get(host)
        if saved and not refresh:
            return saved
        if not create:
            return None
        pair = relay("/api/agg/new")
        if host == "ttyd.ink:443" and (RUN/"no-stats").exists():
            relay("/api/links", dict(pair, action="stats", enabled=False))
        records[host] = {k:pair[k] for k in ("agg_key","agg_secret")}
        with tempfile.NamedTemporaryFile(mode="w", dir=RUN, delete=False) as f:
            json.dump(records, f)
        os.replace(f.name, path)
        return records[host]


def local_names():
    cmd = ["tmux", "-L", "cc-term", "list-sessions", "-F", "#{session_name}"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    if proc.returncode and not any(x in proc.stderr.lower() for x in
                                   ("no server running", "no such file", "no sessions", "connection refused")):
        raise RuntimeError("Cannot read ttyx sessions.")
    return set(proc.stdout.splitlines())


def session_token(installation, value=None):
    """Keep device authorization separate from credentials used by mapping processes."""
    path = RUN / "account.json"
    host = (os.getenv("CC_PROXY_HOST") or "ttyd.ink") + ":" + (os.getenv("CC_PROXY_PORT") or "443")
    with locked("account"):
        records = json.loads(path.read_text()) if path.exists() else {}
        if value is None:
            saved = records.get(host, {})
            return saved.get("session", "") if saved.get("installation") == installation else ""
        if value:
            records[host] = dict(installation=installation, session=value)
        else:
            records.pop(host, None)
        with tempfile.NamedTemporaryFile(mode="w", dir=RUN, delete=False) as f:
            json.dump(records, f)
        os.replace(f.name, path)


def authenticated():
    pair = credentials()
    if not pair:
        return None
    token = session_token(pair["agg_key"])
    return dict(pair, session=token) if token else None


def plan():
    pair = credentials()
    guest = {"plan":"Free", "limit":FREE_REMOTE_LIMIT, "mapped":0, "signed_in":False}
    if not pair:
        return guest
    token = session_token(pair["agg_key"])
    try:
        result = relay("/api/billing/plan", dict(pair, session=token))
    except (OSError, RuntimeError, ValueError, http.client.HTTPException):
        if token:
            raise
        return dict(guest, mapped=None)
    if not token or not result.get("signed_in"):
        return dict(guest, mapped=result.get("mapped", 0))
    return result


def login():
    host = os.getenv("CC_PROXY_HOST") or "ttyd.ink"
    port = int(os.getenv("CC_PROXY_PORT") or 443)
    if port != 443 and host not in ("localhost", "127.0.0.1"):
        raise RuntimeError("Sign-in requires HTTPS.")
    origin = "https://" + host if port == 443 else f"http://{host}:{port}"
    pair = credentials(create=True)
    flow = relay("/api/auth/start", dict(pair, name=platform.node() or "Mac"))
    request = dict(pair, ticket=flow["ticket"], poll=flow["poll"])
    url = origin + "/login#" + flow["ticket"]
    code = flow["code"]
    print("\n  ttyx  /  Sign in")
    print(f"  Pairing code   {code[:4]} {code[4:]}")
    print("  Enter this code in your browser. Only approve your own device.")
    print(f"  {url}\n", flush=True)
    approved = False
    try:
        subprocess.run(["open", url], check=False)
        deadline = time.monotonic() + min(300, int(flow["expires_in"]))
        while time.monotonic() < deadline:
            time.sleep(2)
            response = relay("/api/auth/poll", request)
            if response.get("status") == "pending":
                continue
            if response.get("status") != "approved" or not response.get("session"):
                raise RuntimeError("Sign-in cancelled.")
            session_token(pair["agg_key"], response["session"])
            approved = True
            print("  Signed in as " + response["display"], flush=True)
            return
        raise RuntimeError("Sign-in timed out. Run ttyx login to try again.")
    finally:
        if not approved:
            try:
                relay("/api/auth/cancel", request)
            except (RuntimeError, OSError, ValueError, http.client.HTTPException):
                pass


def account_action(action, args):
    if action == "devices" and args and (len(args) != 2 or args[0] != "--revoke"):
        raise RuntimeError("Usage: ttyx devices [--revoke ID]")
    if action != "devices" and args:
        raise RuntimeError(f"Usage: ttyx {action}")
    if action in ("whoami", "login"):
        data = plan() if authenticated() else {}
        if data.get("signed_in"):
            print("Signed in as " + data["display"])
        elif action == "login":
            login()
        else:
            print("Not signed in · Run ttyx login")
        return
    pair = authenticated()
    if not pair:
        print("Not signed in · Run ttyx login")
        return
    if action == "logout":
        if plan().get("signed_in"):
            relay("/api/auth/logout", pair)
        session_token(pair["agg_key"], "")
        print("Signed out. Local sessions and remote links are unchanged.")
    elif args:
        result = relay("/api/auth/revoke", dict(pair, device=args[1]))
        if result["signed_out"]:
            session_token(pair["agg_key"], "")
        print("Device signed out. Existing remote links are unchanged.")
    else:
        data = relay("/api/auth/devices", pair)
        for item in data["devices"]:
            marker = "  ·  this Mac" if item["device"] == data["current"] else ""
            print(f"  {item['device']}  {item['name']}{marker}")


def start_billing(checkout):
    data = plan() if authenticated() else {}
    if not data.get("signed_in"):
        if not checkout:
            raise RuntimeError("Sign in with ttyx login to manage your subscription.")
        login()
        data = plan()
    pair = authenticated()
    if not data.get("signed_in") or not pair:
        raise RuntimeError("Sign-in was not confirmed. No checkout opened.")
    if checkout and data["plan"] == "Pro":
        print("ttyx Pro is already active. Run ttyx billing to manage it.")
        return
    if checkout:
        pair = dict(pair, offer=OFFER)
    result = relay("/api/billing/" + ("checkout" if checkout else "portal"), pair)
    if checkout and result.get("offer") != OFFER:
        raise RuntimeError("Unable to confirm the monthly price. No checkout opened.")
    url = result["url"]
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ("checkout.stripe.com", "billing.stripe.com"):
        raise RuntimeError("Invalid Stripe redirect.")
    if result["billing"] == "test":
        print("Stripe test mode · use test payment details only.")
    print(f"{SUBSCRIPTION_NAME} · USD 2.99/month · Remote access for 99 sessions" if checkout else "Manage your subscription")
    if subprocess.run(["open", url],check=False).returncode:
        raise RuntimeError("Could not open Stripe. Retry from this Mac.")


def allow_new(names, name):
    """Local creation and recovery have the same offline limit on every plan."""
    if name not in names and len(names) >= LOCAL_SESSION_LIMIT:
        raise RuntimeError(f"Local session limit reached ({LOCAL_SESSION_LIMIT}). Close a session first.")


def ensure(name, command):
    # Check and create in one critical section, before asking iTerm to attach.
    with locked("sessions"):
        names = local_names()
        if name in names:
            if command:
                print("[ttyx] Reattaching without restarting the command.")
            return
        allow_new(names, name)
        args = ["tmux", "-L", "cc-term", "-f", str(HOME / "config/tmux.conf"),
                "new-session", "-d", "-s", name, "-c", os.getenv("CC_TERM_PWD") or os.getcwd()]
        if command:
            args.extend(["/bin/bash", "-c", '"$@"; exec /bin/bash --rcfile "$HOME/.ttyx/config/bash_profile"',
                         "ttyx", *command])
        subprocess.run(args, check=True, timeout=15)


def stop_mapping(path):
    data = json.loads(Path(path).read_text())
    for field, expected in (("tunnel_pid", "cc-tunnel-client.py"), ("pid", "ttyd")):
        pid = data.get(field)
        if not isinstance(pid, int) or pid < 2:
            continue
        # A stale metadata file must not signal an unrelated reused PID.
        cmd = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
        if expected in cmd.stdout and data["token"] in cmd.stdout:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    if "proxy_host" in data:
        os.environ["CC_PROXY_HOST"] = data["proxy_host"]
        os.environ["CC_PROXY_PORT"] = str(data["proxy_port"])
    elif not data.get("tunnel_pid") and not os.getenv("CC_PROXY_HOST"):
        os.environ.update(CC_PROXY_HOST="localhost", CC_PROXY_PORT="9999")
    try:
        relay("/api/unregister", {"token":data["token"]})
    except (ValueError, RuntimeError, OSError, http.client.HTTPException):
        pass  # The control connection closing also releases the registration.


def main(action, *args):
    if action == "stats":
        if args not in ((), ("on",), ("off",)):
            raise RuntimeError("Usage: ttyx stats [on|off]")
        path = RUN / "no-stats"
        if args:
            if (os.getenv("CC_PROXY_HOST") or "ttyd.ink") != "ttyd.ink" or (os.getenv("CC_PROXY_PORT") or "443") != "443":
                raise RuntimeError("Self-hosted relays do not use hosted statistics.")
            enabled = args[0] == "on"
            pair = credentials()
            if pair:
                relay("/api/links", dict(pair, action="stats", enabled=enabled))
            if enabled:
                path.unlink(missing_ok=True)
            else:
                path.touch(mode=0o600)
        print("Hosted relay usage counts · " + ("off" if path.exists() else "on"))
        print("No commands or terminal content in statistics. See https://ttyd.ink/docs#privacy")
    elif action == "credentials":
        pair = credentials(True, os.getenv("CC_REFRESH_CREDENTIALS") == "1")
        print(pair["agg_key"]+"|"+pair["agg_secret"])
    elif action == "stop":
        stop_mapping(args[0])
    elif action == "ensure":
        ensure(args[0],args[1:])
    elif action == "plan":
        data = plan()
        local = len(local_names())
        print("Signed in as " + data["display"] if data.get("signed_in") else "Not signed in · Run ttyx login")
        remote = "offline" if data["mapped"] is None else f"{data['mapped']}/{data['limit']}"
        print(f"ttyx {data['plan']} · Local sessions {local}/{LOCAL_SESSION_LIMIT} · Remote access {remote}")
        if data.get("billing") == "off":
            print("Stripe checkout is not enabled yet.")
        elif data.get("billing") == "test":
            print("Stripe test mode · no real charges.")
    elif action in ("login", "logout", "whoami", "devices"):
        account_action(action, args)
    elif action in ("upgrade", "billing"):
        if args:
            raise RuntimeError(f"Usage: ttyx {action}")
        start_billing(action == "upgrade")
    else:
        raise RuntimeError("Unknown plan action.")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except KeyboardInterrupt:
        print("\n[ttyx] Cancelled.", file=sys.stderr)
        sys.exit(130)
    except (RuntimeError, OSError, ValueError, KeyError, http.client.HTTPException, subprocess.SubprocessError) as exc:
        print("[ttyx]", str(exc) if isinstance(exc, RuntimeError) else "Could not complete this request. Check your connection and retry.",file=sys.stderr)
        sys.exit(1)
