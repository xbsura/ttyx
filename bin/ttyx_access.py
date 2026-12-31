"""Persistent link aliases, private session gates and per-source attempt windows."""
import asyncio
from contextlib import closing
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from ttyx_billing import BillingError

DAY = 86400
LINK_LIMIT = 100
PASSWORD_LIMIT = 10
GRANT_TTL = 8 * 3600


def source_ip(peer, headers, trust_proxy):
    """Only the configured edge may supply the client address."""
    address = peer
    if trust_proxy:
        address = headers.get("x-forwarded-for", peer).split(",")[-1].strip()
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        ip = ipaddress.ip_address(peer)
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def transport_id(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_path():
    # Neither half of a viewer link is the directory key or a tunnel credential.
    return secrets.token_hex(6) + "/" + secrets.token_hex(16)


def password_digest(username, password, salt):
    contents = json.dumps([username, password], ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.pbkdf2_hmac("sha256", contents, bytes.fromhex(salt), 600000).hex()


def valid_pair(user, password):
    return (isinstance(user, str) and isinstance(password, str) and 0 < len(user) <= 256
            and 0 < len(password) <= 1024 and bool(user.strip()))


class Access:
    def __init__(self, data_dir):
        root = Path(data_dir)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = root / "access.sqlite"
        key = root / "access.key"
        if not key.exists():
            with open(key, "xb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(secrets.token_bytes(32))
        self.secret = key.read_bytes()
        if len(self.secret) != 32:
            raise RuntimeError("Invalid relay access key")
        self.grants = {}
        self.viewers = {}
        self._workers = None
        self.next_cleanup = 0
        with closing(self.connect()) as db:
            os.chmod(self.db, 0o600)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS directories(
                    owner TEXT PRIMARY KEY, alias TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS links(
                    owner TEXT, name TEXT, transport TEXT UNIQUE NOT NULL,
                    path TEXT UNIQUE NOT NULL, gate TEXT, PRIMARY KEY(owner,name));
                CREATE TABLE IF NOT EXISTS limits(
                    scope TEXT PRIMARY KEY, hits TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS expiry ON limits(expires);
            """)

    @property
    def workers(self):
        if self._workers is None:
            self._workers = asyncio.Semaphore(4)
        return self._workers

    def connect(self):
        return sqlite3.connect(self.db, timeout=3)

    def scope(self, category, value):
        return hmac.digest(self.secret, (category + "\0" + value).encode(), "sha256").hex()

    def allowed(self, ip, bucket="", record=False):
        """Reserve an attempt atomically. Block for a full day from the last allowed attempt."""
        now = int(time.time())
        key = self.scope("attempt:" + bucket, ip)
        limit = PASSWORD_LIMIT if bucket else LINK_LIMIT
        with closing(self.connect()) as db, db:
            if record:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT hits,expires FROM limits WHERE scope=?", (key,)).fetchone()
            hits = json.loads(row[0]) if row and row[1] > now else []
            if len(hits) >= limit:
                return False
            if record:
                hits = [stamp for stamp in hits if stamp > now - DAY]
                hits.append(now)
                db.execute("INSERT OR REPLACE INTO limits VALUES(?,?,?)", (key,json.dumps(hits),now+DAY))
                if now >= self.next_cleanup:
                    db.execute("DELETE FROM limits WHERE expires<=?", (now,))
                    self.next_cleanup = now + 3600
        return True

    def make_gate(self, user, password):
        if not valid_pair(user, password):
            raise BillingError(400, "Provide both -u USER and -p PASSWORD.")
        salt = secrets.token_hex(16)
        return dict(salt=salt, digest=password_digest(user, password, salt),
                    bucket=self.scope("gate", password))

    async def unlock(self, ip, info, user, password):
        gate = info["gate"]
        if not self.allowed(ip, gate["bucket"], record=True):
            return None
        if not valid_pair(user, password):
            return None
        path = info["path"]
        async with self.workers:
            result = await asyncio.to_thread(password_digest, user, password, gate["salt"])
        if path != info["path"] or not secrets.compare_digest(result, gate["digest"]):
            return None
        now = time.time()
        self.grants = {k:v for k,v in self.grants.items() if v[2] > now}
        token = secrets.token_urlsafe(32)
        self.grants[token] = (path, ip, now + GRANT_TTL)
        return token

    def authorized(self, ip, info, headers):
        if not info["protected"]:
            return True
        for part in headers.get("cookie","").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "ttyx_pass":
                grant = self.grants.get(value)
                if grant and grant[0] == info["path"] and grant[1] == ip and grant[2] > time.time():
                    return True
        return False

    def disconnect(self, path):
        for writer in self.viewers.pop(path, set()):
            writer.close()
        for grant, value in list(self.grants.items()):
            if value[0] == path:
                del self.grants[grant]

    def directory(self, owner):
        with closing(self.connect()) as db:
            row = db.execute("SELECT alias FROM directories WHERE owner=?", (owner,)).fetchone()
        return row[0] if row else owner

    def resolve(self, alias, owners):
        if not alias:
            return None
        with closing(self.connect()) as db:
            row = db.execute("SELECT owner FROM directories WHERE alias=?", (alias,)).fetchone()
            if row:
                return row[0] if row[0] in owners else None
            if alias in owners and not db.execute("SELECT 1 FROM directories WHERE owner=?", (alias,)).fetchone():
                return alias
        return None

    def register(self, owner, name, token, gate, modern, resume):
        internal = transport_id(token)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT transport,path,gate FROM links WHERE owner=? AND name=?",
                             (owner,name)).fetchone()
            if row and row[0] == internal:
                if gate and not resume:
                    db.execute("UPDATE links SET gate=? WHERE transport=?", (json.dumps(gate), internal))
                    return row[1], gate
                return row[1], json.loads(row[2]) if row[2] else None
            if db.execute("SELECT 1 FROM links WHERE transport=?", (internal,)).fetchone():
                raise BillingError(409, "Registration conflict.")
            if resume:
                raise BillingError(409, "Link is no longer active. Enable remote access again.")
            if row and row[2] and not gate:
                gate = json.loads(row[2])
            path = new_path() if modern else owner + "/" + token
            db.execute("INSERT INTO links VALUES(?,?,?,?,?) ON CONFLICT(owner,name) DO UPDATE SET "
                       "transport=excluded.transport,path=excluded.path,gate=excluded.gate",
                       (owner, name, internal, path, json.dumps(gate) if gate else None))
        return path, gate

    def forget(self, token):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM links WHERE transport=?", (transport_id(token),))

    def refresh(self, owner, items, user=False):
        """One transaction for a multi-selection. No tmux, tunnel or account changes."""
        changes = []
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if user:
                db.execute("INSERT OR REPLACE INTO directories VALUES(?,?)", (owner,secrets.token_hex(16)))
            for item in items:
                path = new_path()
                if not db.execute("UPDATE links SET path=? WHERE owner=? AND path=?",
                                  (path,owner,item["path"])).rowcount:
                    raise BillingError(409, "Session changed. Try again.")
                changes.append((item,path))
        for item, path in changes:
            self.disconnect(item["path"])
            item["path"] = path
