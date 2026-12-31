"""Browser approval, account identities and revocable ttyx device sessions."""
import base64
from contextlib import closing
from email.message import EmailMessage
import hashlib
import json
import os
import re
import secrets
import smtplib
import ssl
import threading
import time
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from ttyx_billing import BillingError

LOGIN_SECONDS = 300
SESSION_SECONDS = 90 * 86400
OAUTH = {
    "github": ("https://github.com/login/oauth/authorize", "https://github.com/login/oauth/access_token",
               "https://api.github.com/user", "read:user"),
    "google": ("https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token",
               "https://openidconnect.googleapis.com/v1/userinfo", "openid email"),
}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def encode(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def same(expected, actual):
    return (bool(expected) and isinstance(actual, str) and actual.isascii()
            and secrets.compare_digest(expected, actual))


def label(value):
    return re.sub(r"[^a-zA-Z0-9@+._ -]", "", str(value))[:64].strip() or "Mac"


def oauth_config(provider):
    return tuple(os.getenv("TTYX_" + provider.upper() + suffix) for suffix in ("_ID", "_SECRET"))


def oauth_identity(provider, origin, verifier, code):
    client_id, secret = oauth_config(provider)
    _, token_url, user_url, _ = OAUTH[provider]
    fields = dict(client_id=client_id, client_secret=secret, code=code, code_verifier=verifier,
                  redirect_uri=origin + "/login", grant_type="authorization_code")
    headers = {"Accept": "application/json", "User-Agent": "ttyx"}
    with urlopen(Request(token_url, urlencode(fields).encode(), headers), timeout=10) as resp:
        token = json.load(resp)["access_token"]
    headers["Authorization"] = "Bearer " + token
    with urlopen(Request(user_url, headers=headers), timeout=10) as resp:
        user = json.load(resp)
    if provider == "github" and user.get("id"):
        return ("github:" + str(user["id"]), "GitHub @" + label(user["login"]))
    if provider == "google" and user.get("sub") and user.get("email_verified") is True:
        return ("google:" + user["sub"], "Google " + label(user["email"]))
    raise BillingError(403, "Provider did not verify this account.")


def email_code(address, code):
    msg = EmailMessage()
    msg["From"] = os.environ["TTYX_SMTP_FROM"]
    msg["To"] = address
    msg["Subject"] = "Your ttyx sign-in code"
    msg.set_content(f"Your ttyx code is {code}. It expires within five minutes. Never share this code.")
    host, port = os.environ["TTYX_SMTP_HOST"], int(os.getenv("TTYX_SMTP_PORT", "465"))
    ctx = ssl.create_default_context()
    with (smtplib.SMTP_SSL(host, port, context=ctx, timeout=10) if port == 465 else
          smtplib.SMTP(host, port, timeout=10)) as smtp:
        if port != 465:
            smtp.starttls(context=ctx)
        smtp.login(os.environ["TTYX_SMTP_USER"], os.environ["TTYX_SMTP_PASSWORD"])
        smtp.send_message(msg)


class Accounts:
    def __init__(self, billing):
        self.billing = billing
        self.origin = billing.origin
        self.rp = urlparse(self.origin).hostname
        self.lock = threading.RLock()
        self.pending = {}
        self.limits = {}
        with closing(billing.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users(
                    uid TEXT PRIMARY KEY, subject TEXT UNIQUE NOT NULL, display TEXT NOT NULL,
                    public_key BLOB, sign_count INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS devices(
                    installation TEXT PRIMARY KEY, uid TEXT NOT NULL REFERENCES users(uid),
                    device TEXT NOT NULL UNIQUE, name TEXT NOT NULL, token_hash TEXT NOT NULL,
                    expires INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS devices_user ON devices(uid);
            """)

    def session(self, owner, data, required=True):
        token = data.get("session")
        if isinstance(token, str) and token:
            with closing(self.billing.connect()) as db:
                row = db.execute("""SELECT uid, display, device FROM devices JOIN users USING(uid)
                    WHERE installation=? AND token_hash=? AND expires>?""",
                                 (owner, digest(token), int(time.time()))).fetchone()
            if row:
                return dict(row)
        if required:
            raise BillingError(401, "Sign in with ttyx login first.")

    def group(self, owner):
        """Keep each installation's remote URLs separate, sharing only the quota."""
        with closing(self.billing.connect()) as db:
            now = int(time.time())
            row = db.execute("SELECT uid FROM devices WHERE installation=? AND expires>?", (owner, now)).fetchone()
            if not row:
                return owner, {owner}
            return row[0], {r[0] for r in db.execute(
                "SELECT installation FROM devices WHERE uid=? AND expires>?", (row[0], now))}

    def _issue(self, request):
        owner = request["owner"]
        subject, display = request["identity"]
        session, device = secrets.token_urlsafe(32), secrets.token_hex(6)
        with closing(self.billing.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT uid,display FROM users WHERE subject=?", (subject,)).fetchone()
            if user:
                if "public_key" in request:
                    raise BillingError(409, "Passkey already registered. Sign in again.")
                uid, display = user
            else:
                uid = "user_" + secrets.token_hex(16)
                db.execute("INSERT INTO users VALUES(?,?,?,?,?)",
                           (uid, subject, display, request.get("public_key"), request.get("counter", 0)))
            existing = db.execute("SELECT uid FROM devices WHERE installation=? AND expires>?",
                                  (owner, int(time.time()))).fetchone()
            if existing and existing[0] != uid:
                raise BillingError(409, "Another account is signed in. Run ttyx logout first.")
            # Preserve pre-login Checkout sessions, Customer IDs and paid time.
            if self.billing.enabled and db.execute("SELECT 1 FROM accounts WHERE owner=?", (owner,)).fetchone():
                if db.execute("SELECT 1 FROM accounts WHERE owner=?", (uid,)).fetchone():
                    raise BillingError(409, "Two billing records exist. Contact support before subscribing.")
                db.execute("UPDATE accounts SET owner=? WHERE owner=?", (uid, owner))
            db.execute("INSERT OR REPLACE INTO devices VALUES(?,?,?,?,?,?)",
                       (owner, uid, device, request["name"], digest(session), int(time.time()) + SESSION_SECONDS))
        return dict(session=session, display=display, device=device, status="approved")

    def devices(self, owner, action, data):
        with self.lock:
            user = self.session(owner, data)
            with closing(self.billing.connect()) as db, db:
                if action == "devices":
                    rows = db.execute("""SELECT device,name FROM devices
                        WHERE uid=? AND expires>? ORDER BY name,device""", (user["uid"], int(time.time())))
                    return dict(current=user["device"], devices=[dict(r) for r in rows])
                device = user["device"] if action == "logout" else data.get("device")
                target = db.execute("SELECT installation FROM devices WHERE uid=? AND device=?",
                                    (user["uid"], device)).fetchone()
                if not target:
                    raise BillingError(404, "Device not found.")
                db.execute("DELETE FROM devices WHERE uid=? AND device=?", (user["uid"], device))
                for request in self.pending.values():
                    if request["owner"] == target[0]:
                        request["cancelled"] = True
                return {"signed_out": device == user["device"]}

    def _rate(self, key, count, seconds):
        now = time.monotonic()
        if len(self.limits) > 4096:
            self.limits = {k: v for k, v in self.limits.items() if v[0] > now}
        until, used = self.limits.get(key, (0, 0))
        if until <= now:
            until, used = now + seconds, 0
        if used >= count or len(self.limits) > 8192:
            raise BillingError(429, "Too many attempts. Try again later.")
        self.limits[key] = (until, used + 1)

    def handle(self, action, data, owner="", ip=""):
        if action in ("devices", "logout", "revoke"):
            return self.devices(owner, action, data)
        with self.lock:
            now = time.monotonic()
            self.pending = {k:v for k,v in self.pending.items() if v["expires"] > now}
            if action == "start":
                self._rate(("start", ip), 30, 300)
                if len(self.pending) >= 2048:
                    raise BillingError(429, "Sign-in is busy. Try again later.")
                ticket, poll = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
                pin = f"{secrets.randbelow(10**8):08}"
                self.pending[ticket] = dict(owner=owner, poll=poll, code=pin, name=label(data.get("name","Mac")),
                                            expires=now + LOGIN_SECONDS, tries=0)
                return dict(ticket=ticket, poll=poll, code=pin, expires_in=LOGIN_SECONDS)
            ticket = data.get("ticket")
            req = self.pending.get(ticket)
            if not req or req.get("cancelled"):
                raise BillingError(410, "Sign-in expired or cancelled. Start again from ttyx.")
            if action in ("poll", "cancel"):
                if owner != req["owner"] or not same(req["poll"], data.get("poll")):
                    raise BillingError(403, "Invalid device request.")
                if action == "cancel":
                    self.pending.pop(ticket)
                    return {"status":"cancelled"}
                if "identity" not in req:
                    return {"status":"pending"}
                self.pending.pop(ticket)
                return self._issue(req)
            if "identity" in req or req["tries"] >= 5:
                raise BillingError(410, "Start a new sign-in from ttyx.")
            if action == "pair":
                if not same(req.get("code"), data.get("code")):
                    req["tries"] += 1
                    raise BillingError(403, "Check the code in your terminal.")
                req.pop("code")
                req["browser"] = secrets.token_urlsafe(32)
                providers = [p for p in OAUTH if all(oauth_config(p))]
                if all(os.getenv("TTYX_SMTP_" + k) for k in ("HOST", "FROM", "USER", "PASSWORD")):
                    providers.append("email")
                req["providers"] = providers
                return dict(browser=req["browser"], name=req["name"], providers=providers)
            if not same(req.get("browser"), data.get("browser")):
                raise BillingError(403, "Check your pairing code.")
            if action == "deny":
                req["cancelled"] = True
                return {"status":"cancelled"}
            if action in ("register", "signin"):
                return self._options(req, action)
            if action == "passkey":
                from webauthn.helpers.exceptions import WebAuthnException
                try:
                    return self._verify(req, data["credential"])
                except WebAuthnException:
                    raise BillingError(403, "Could not verify this passkey. Try again.")
            if action == "oauth" and data.get("provider") in OAUTH and data["provider"] in req["providers"]:
                provider = data["provider"]
                state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
                req["oauth"] = provider, state, verifier
                url, _, _, scope = OAUTH[provider]
                query = urlencode(dict(client_id=oauth_config(provider)[0], response_type="code", scope=scope,
                                       redirect_uri=self.origin + "/login", state=state, code_challenge_method="S256",
                                       code_challenge=encode(hashlib.sha256(verifier.encode()).digest())))
                return {"url":url + "?" + query}
            if action == "oauth-finish" and "oauth" in req:
                provider, state, verifier = req.pop("oauth")
                if not same(state, data.get("state")) or not data.get("authorization"):
                    raise BillingError(403, "Invalid authorization response.")
            elif action == "email" and "email" in req["providers"]:
                address = data["email"].strip().lower()
                if len(address) > 254 or not re.fullmatch(r"[a-z0-9.+_%-]+@[a-z0-9.-]+\.[a-z]{2,}", address):
                    raise BillingError(400, "Enter a valid email address.")
                self._rate(("mail", ip), 10, 600)
                self._rate(("address", address), 1, 60)
                code = f"{secrets.randbelow(10**8):08}"
                req["mail"] = (address, code)
            elif action == "email-finish" and "mail" in req:
                address, code = req["mail"]
                if not same(code, data.get("otp")):
                    req["tries"] += 1
                    raise BillingError(403, "Check your email code.")
                req["identity"] = ("email:" + address, "Email " + label(address))
                return {"status":"approved"}
            else:
                raise BillingError(400, "Unsupported sign-in method.")
        # Network I/O must never hold the device lock.
        if action == "email":
            email_code(address, code)
            return {"status":"sent"}
        identity = oauth_identity(provider, self.origin, verifier, data["authorization"])
        with self.lock:
            if self.pending.get(ticket) is not req or "identity" in req or req.get("cancelled"):
                raise BillingError(410, "Sign-in already completed or cancelled.")
            req["identity"] = identity
        return {"status":"approved"}

    def _options(self, req, action):
        import webauthn
        from webauthn.helpers.structs import AuthenticatorSelectionCriteria, ResidentKeyRequirement, UserVerificationRequirement
        choice = UserVerificationRequirement.REQUIRED
        if action == "register":
            name = "ttyx-" + secrets.token_hex(5)
            opts = webauthn.generate_registration_options(
                rp_id=self.rp, rp_name="ttyx", user_name=name, user_id=secrets.token_bytes(32),
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED, user_verification=choice))
        else:
            name = ""
            opts = webauthn.generate_authentication_options(rp_id=self.rp, user_verification=choice)
        req["challenge"] = (opts.challenge, name)
        return json.loads(webauthn.options_to_json(opts))

    def _verify(self, req, credential):
        import webauthn
        challenge, name = req.pop("challenge")
        params = dict(credential=credential, expected_challenge=challenge, expected_rp_id=self.rp,
                      expected_origin=self.origin, require_user_verification=True)
        with closing(self.billing.connect()) as db, db:
            if name:
                result = webauthn.verify_registration_response(**params)
                subject = "passkey:" + encode(result.credential_id)
                if db.execute("SELECT 1 FROM users WHERE subject=?", (subject,)).fetchone():
                    raise BillingError(409, "This passkey is already in use.")
                req.update(public_key=result.credential_public_key, counter=result.sign_count)
            else:
                subject = "passkey:" + credential["id"]
                user = db.execute("SELECT * FROM users WHERE subject=?", (subject,)).fetchone()
                if not user:
                    raise BillingError(403, "Unknown passkey. Use your original passkey or create an account.")
                result = webauthn.verify_authentication_response(
                    **params, credential_public_key=user["public_key"], credential_current_sign_count=user["sign_count"])
                db.execute("UPDATE users SET sign_count=? WHERE subject=?", (result.new_sign_count, subject))
                name = user["display"]
            req["identity"] = (subject, name)
        return {"status":"approved"}
