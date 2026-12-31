#!/usr/bin/env python3
"""Provision a dedicated ttyx Price, portal configuration and Stripe webhook."""
import argparse
import getpass
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from ttyx_billing import stripe_request, BillingError, MONTHLY_CENTS, CURRENCY, SUBSCRIPTION_NAME, EVENTS


# Use the operator's existing catalog. Never create a second live product.
LIVE_PRICE = os.getenv("TTYX_STRIPE_PRICE", "")
LIVE_PRODUCT = os.getenv("TTYX_STRIPE_PRODUCT", "")


def provision(mode, setup_key, runtime_key, webhook_secret=None):
    if not re.fullmatch(r"(?:rk|sk)_" + mode + "_[a-zA-Z0-9_]+", setup_key):
        raise ValueError("Setup key and mode do not match.")
    if not re.fullmatch(r"rk_" + mode + "_[a-zA-Z0-9_]+", runtime_key):
        raise ValueError("Use a restricted runtime key for this environment.")
    if webhook_secret is not None and not re.fullmatch(r"whsec_[a-zA-Z0-9_]+",webhook_secret):
        raise ValueError("Invalid webhook signing secret.")
    base = "https://ttyd.ink"
    def create(resource, fields):
        return stripe_request(setup_key, resource, fields, "ttyx-usd299-"+mode+"-"+resource.replace("/", "-"))

    if mode == "live":
        if not re.fullmatch(r"price_[a-zA-Z0-9_]+", LIVE_PRICE) or not re.fullmatch(r"prod_[a-zA-Z0-9_]+", LIVE_PRODUCT):
            raise ValueError("Set TTYX_STRIPE_PRODUCT and TTYX_STRIPE_PRICE to existing live IDs.")
        price = stripe_request(setup_key, "prices/" + LIVE_PRICE)
        if price["product"] != LIVE_PRODUCT or price["id"] != LIVE_PRICE:
            raise ValueError("Expected the configured TTYX Subscription price.")
    else:
        price = create("prices", {
            "unit_amount": MONTHLY_CENTS, "currency":CURRENCY, "recurring[interval]":"month",
            "product_data[name]":SUBSCRIPTION_NAME, "lookup_key":"ttyx_pro_monthly_usd_299",
        })
    checked = stripe_request(runtime_key, "prices/" + price["id"])
    recurring = checked.get("recurring") or {}
    if (not checked.get("active") or checked["livemode"] != (mode=="live")
            or checked["unit_amount"] != MONTHLY_CENTS or checked["currency"] != CURRENCY
            or recurring.get("interval") != "month" or recurring.get("interval_count") != 1
            or recurring.get("usage_type") != "licensed"):
        raise ValueError("Expected an active USD 2.99 monthly subscription.")
    portal = create("billing_portal/configurations", {
        "business_profile[headline]":"Manage your TTYX Subscription",
        "features[invoice_history][enabled]":"true",
        "features[payment_method_update][enabled]":"true",
        "features[subscription_cancel][enabled]":"true",
        "features[subscription_cancel][mode]":"at_period_end",
        "default_return_url":base+"/#pricing",
    })
    endpoint = {"secret":webhook_secret} if webhook_secret else create("webhook_endpoints", {
        "url":base+"/api/billing/webhook", "enabled_events[]":list(EVENTS),
        "description":"TTYX Subscription events", "api_version":"2025-03-31.basil",
    })
    return {"TTYX_STRIPE_MODE":mode,"TTYX_STRIPE_KEY":runtime_key,
            "TTYX_STRIPE_WEBHOOK_SECRET":endpoint["secret"],"TTYX_STRIPE_PRICE":price["id"],
            "TTYX_STRIPE_PORTAL":portal["id"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["test","live"])
    parser.add_argument("--existing-webhook", action="store_true",
                        help="Use an existing live price and a dashboard-created endpoint without a setup key.")
    args = parser.parse_args()
    if args.existing_webhook and args.mode != "live":
        parser.error("--existing-webhook requires live mode")
    if os.geteuid() or not sys.stdin.isatty():
        sys.exit("Run interactively as root on the ttyx relay.")
    dest = Path("/etc/ttyx/stripe.env")
    dest.parent.mkdir(exist_ok=True,mode=0o700)
    backup = dest.with_suffix(".test")
    if dest.exists():
        if args.mode != "live" or "TTYX_STRIPE_MODE=test" not in dest.read_text() or backup.exists():
            sys.exit("Existing configuration preserved. Inspect it before re-provisioning.")
    os.umask(0o077)
    if args.mode == "live":
        LIVE_PRODUCT = LIVE_PRODUCT or input("Existing Stripe product ID (prod_...): ").strip()
        LIVE_PRICE = LIVE_PRICE or input("Existing Stripe price ID (price_...): ").strip()
    try:
        if args.existing_webhook:
            restricted = getpass.getpass("TTYX Subscription live restricted key (hidden): ").strip()
            webhook = getpass.getpass("TTYX Subscription webhook signing secret (hidden): ").strip()
            config = provision("live", restricted, restricted, webhook)
        else:
            config = provision(args.mode, getpass.getpass("Stripe setup key (never saved): "),
                               getpass.getpass("Stripe restricted runtime key: "))
    except (BillingError, ValueError) as error:
        sys.exit(str(error))
    with tempfile.NamedTemporaryFile(mode="w",dir=dest.parent,delete=False) as f:
        for name,value in config.items():
            f.write(f"{name}={value}\n")
    if dest.exists():
        os.link(dest,backup)
    os.replace(f.name,dest)
    subprocess.run(["systemctl","restart","cc-term-proxy"],check=True)
    print(f"ttyx Stripe {args.mode} configuration installed.")
