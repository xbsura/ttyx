"""Relay-side subscription ledger. No Stripe credentials or card data go to the CLI."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

FREE = 5
PRO = 99
MONTHLY_CENTS = 299
CURRENCY = "usd"
SUBSCRIPTION_NAME = "TTYX Subscription"
OFFER = {"currency": CURRENCY, "amount": MONTHLY_CENTS, "interval": "month"}
EVENTS = (
    "checkout.session.completed", "customer.subscription.created",
    "customer.subscription.updated", "customer.subscription.deleted",
    "invoice.paid", "invoice.payment_failed",
)


class BillingError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def stripe_request(key, path, fields=None, idempotency=None):
    headers = {"Authorization": "Bearer " + key, "Stripe-Version": "2025-03-31.basil"}
    if idempotency:
        headers["Idempotency-Key"] = idempotency
    payload = None if fields is None else urlencode(fields, doseq=True).encode()
    request = Request("https://api.stripe.com/v1/" + path, data=payload, headers=headers)
    try:
        with urlopen(request, timeout=12) as response:
            return json.load(response)
    except (OSError, ValueError) as exc:
        raise BillingError(502, "Stripe is unavailable. Please retry later.") from exc


def verify_event(raw, signature, secret):
    """Validate the exact bytes before decoding the event."""
    pairs = [p.strip().partition("=") for p in signature.split(",")]
    timestamp = next((v for k, _, v in pairs if k == "t"), "")
    if not timestamp.isascii() or not timestamp.isdigit() or len(timestamp) > 12 or abs(time.time()-int(timestamp)) > 300:
        raise BillingError(400, "Invalid webhook timestamp.")
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if not any(k == "v1" and v.isascii() and hmac.compare_digest(v, expected) for k, _, v in pairs):
        raise BillingError(400, "Invalid webhook signature.")
    return json.loads(raw)


class Billing:
    def __init__(self, data_dir):
        self.key = os.getenv("TTYX_STRIPE_KEY", "")
        self.secret = os.getenv("TTYX_STRIPE_WEBHOOK_SECRET", "")
        self.price = os.getenv("TTYX_STRIPE_PRICE", "")
        self.portal_config = os.getenv("TTYX_STRIPE_PORTAL", "")
        self.mode = os.getenv("TTYX_STRIPE_MODE", "test")
        self.origin = os.getenv("TTYX_PUBLIC_ORIGIN", "https://ttyd.ink").rstrip("/")
        self.enabled = (self.mode in ("test", "live") and
                        self.key.startswith(("sk_"+self.mode+"_", "rk_"+self.mode+"_")) and
                        self.secret.startswith("whsec_") and self.price.startswith("price_") and
                        self.origin.startswith("https://"))
        self.db = Path(data_dir) / ("billing-live.sqlite" if self.mode == "live" else "billing-test.sqlite")
        self.lock = threading.Lock()
        if self.enabled:
            self.db.parent.mkdir(parents=True, exist_ok=True)
            with self.connect() as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS accounts (
                        owner TEXT PRIMARY KEY, customer TEXT UNIQUE, nonce TEXT NOT NULL,
                        checkout TEXT, paid_until INTEGER NOT NULL DEFAULT 0, price TEXT
                    );
                    CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, received INTEGER NOT NULL);
                """)

    def connect(self):
        db = sqlite3.connect(self.db, timeout=2)
        db.row_factory = sqlite3.Row
        return db

    def plan(self, owner):
        result = {"plan": "Free", "limit": FREE, "billing": self.mode if self.enabled else "off"}
        if self.enabled:
            with self.connect() as db:
                row = db.execute("SELECT paid_until, price FROM accounts WHERE owner=?", (owner,)).fetchone()
            if row and row["price"] == self.price and row["paid_until"] > time.time():
                result.update(plan="Pro", limit=PRO, paid_until=row["paid_until"])
        return result

    def valid_price(self, price):
        recurring = price.get("recurring") or {}
        return (price.get("id") == self.price and price.get("currency") == CURRENCY and
                price.get("unit_amount") == MONTHLY_CENTS and recurring.get("interval") == "month"
                and recurring.get("interval_count") == 1 and recurring.get("usage_type") == "licensed")

    def api(self, *args):
        return stripe_request(self.key, *args)

    def subscriptions(self, customer):
        # Each account has its own Stripe customer, including migrated installations. Never trust
        # browser returns, event order, or a plan/price supplied by a client.
        data = self.api("subscriptions?" + urlencode({
            "customer": customer, "status": "all", "limit": 100, "expand[]": "data.latest_invoice"}))
        paid_until, subscribed = 0, False
        for sub in data["data"]:
            if sub["customer"] != customer or sub["status"] in ("canceled", "incomplete_expired"):
                continue
            subscribed = True
            invoice = sub.get("latest_invoice") or {}
            if sub["status"] != "active" or invoice.get("status") != "paid":
                continue
            for item in sub["items"]["data"]:
                if self.valid_price(item["price"]) and item.get("quantity") == 1:
                    end = item.get("current_period_end") or sub.get("current_period_end", 0)
                    paid_until = max(paid_until, int(end))
        return paid_until, subscribed

    def handle_event(self, raw, signature):
        event = verify_event(raw, signature, self.secret)
        if event.get("livemode") is not (self.mode == "live"):
            raise BillingError(400, "Stripe environment mismatch.")
        if event.get("type") not in EVENTS:
            return {"received": True}
        customer = event["data"]["object"].get("customer")
        with self.connect() as db:
            if (not customer or not db.execute("SELECT 1 FROM accounts WHERE customer=?", (customer,)).fetchone()
                    or db.execute("SELECT 1 FROM events WHERE id=?", (event["id"],)).fetchone()):
                return {"received": True}
            end, _ = self.subscriptions(customer)
            db.execute("UPDATE accounts SET paid_until=?, price=? WHERE customer=?", (end, self.price, customer))
            db.execute("INSERT INTO events VALUES(?,?)", (event["id"], int(time.time())))
            db.execute("DELETE FROM events WHERE received < ?", (int(time.time())-31*86400,))
        return {"received": True}

    def checkout(self, owner):
        price = self.api("prices/" + self.price)
        if not price.get("active") or not self.valid_price(price) or price.get("livemode") is not (self.mode == "live"):
            raise BillingError(503, "Stripe price must be USD 2.99 per month.")
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO accounts(owner,nonce) VALUES(?,?)", (owner,secrets.token_hex(16)))
            db.commit()
            row = db.execute("SELECT * FROM accounts WHERE owner=?", (owner,)).fetchone()
            customer, nonce = row["customer"], row["nonce"]
            if not customer:
                customer = self.api("customers", {"description":SUBSCRIPTION_NAME}, "ttyx-customer-"+nonce)["id"]
                db.execute("UPDATE accounts SET customer=? WHERE owner=?", (customer,owner))
                db.commit()
            end, subscribed = self.subscriptions(customer)
            db.execute("UPDATE accounts SET paid_until=?, price=? WHERE owner=?", (end,self.price,owner))
            db.commit()
            if subscribed:
                raise BillingError(409, "A subscription already exists. Run ttyx billing to manage it.")
            if row["checkout"]:
                previous = self.api("checkout/sessions/" + row["checkout"] + "?expand[]=line_items")
                items = previous.get("line_items", {}).get("data", [])
                if (previous["status"] == "open" and previous.get("customer") == customer
                        and previous.get("mode") == "subscription" and len(items) == 1
                        and items[0].get("quantity") == 1 and self.valid_price(items[0].get("price") or {})):
                    return previous
                nonce = secrets.token_hex(16)
                db.execute("UPDATE accounts SET nonce=?, checkout=NULL WHERE owner=?", (nonce,owner))
                db.commit()
            checkout = self.api("checkout/sessions", {
                "mode":"subscription", "customer":customer, "locale":"auto",
                "line_items[0][price]":self.price, "line_items[0][quantity]":1,
                "success_url":self.origin+"/?checkout=return#pricing",
                "cancel_url":self.origin+"/?checkout=cancel#pricing",
            }, "ttyx-checkout-"+self.price+"-"+nonce)
            db.execute("UPDATE accounts SET checkout=? WHERE owner=?", (checkout["id"],owner))
            return checkout

    def portal(self, owner):
        with self.connect() as db:
            row = db.execute("SELECT customer FROM accounts WHERE owner=?", (owner,)).fetchone()
        if not row or not row[0]:
            raise BillingError(404, "No Stripe customer yet. Run ttyx upgrade first.")
        args = {"customer":row[0], "return_url":self.origin+"/#pricing", "locale":"auto"}
        if self.portal_config:
            args["configuration"] = self.portal_config
        return self.api("billing_portal/sessions", args)

    def execute(self, action, owner="", raw=b"", signature=""):
        if not self.enabled:
            raise BillingError(503, "Stripe checkout is not enabled. No payment was taken.")
        # Stripe I/O runs in a worker, never on the terminal forwarding loop.
        with self.lock:
            if action == "webhook":
                return self.handle_event(raw, signature)
            obj = self.checkout(owner) if action == "checkout" else self.portal(owner)
            url = urlparse(obj["url"])
            if url.scheme != "https" or url.hostname not in ("checkout.stripe.com", "billing.stripe.com"):
                raise BillingError(502, "Unexpected Stripe URL.")
            result = {"url":obj["url"],"billing":self.mode}
            if action == "checkout":
                result["offer"] = OFFER
            return result
