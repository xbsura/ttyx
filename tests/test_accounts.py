"""CLI, browser pairing and account-scoped billing, with no real mail or Stripe calls."""
import asyncio
from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time
import unittest
from unittest.mock import patch, Mock, AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"bin"))
import ttyx_plan as cli
import ttyx_auth as auth
from ttyx_billing import BillingError


class AccountsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, TTYX_STRIPE_KEY="rk_test_fixture", TTYX_STRIPE_MODE="test",
                         TTYX_STRIPE_WEBHOOK_SECRET="whsec_test", TTYX_STRIPE_PRICE="price_test",
                         TTYX_PUBLIC_ORIGIN="https://example.test", TTYX_HOSTED="1",
                         TTYX_SMTP_HOST="example.test", TTYX_SMTP_USER="mock", TTYX_SMTP_PASSWORD="stub",
                         TTYX_SMTP_FROM="stub@example.test")
        env.start()
        self.addCleanup(env.stop)
        Path(tmp.name, "agg_keys.json").write_text(json.dumps({"one":"secret", "two":"other"}))
        self.server = runpy.run_path(str(ROOT/"bin/cc-proxy-server.py"))["ProxyServer"](
            0, "", str(ROOT/"config/ttyd/index.html"), tmp.name)
        self.accounts = self.server.accounts
        self.pair = dict(agg_key="one",agg_secret="secret")
        self.second = dict(agg_key="two",agg_secret="other")

    def login(self, owner="one", email="one@example.test"):
        handle = self.accounts.handle
        flow = handle("start", {"name":owner}, owner)
        browser = dict(ticket=flow["ticket"], browser=handle("pair", flow)["browser"])
        with patch.object(auth,"email_code") as send:
            handle("email", dict(browser,email=email))
            code = send.call_args.args[1]
        handle("email-finish", dict(browser,otp=code))
        result = handle("poll",flow,owner)
        with self.assertRaises(BillingError):
            handle("poll",flow,owner)
        return result

    def request(self, action, data):
        writer = Mock()
        writer.drain = AsyncMock()
        asyncio.run(self.server._handle_billing(writer, action, json.dumps(data).encode(), {}))
        header, body = writer.write.call_args.args[0].split(b"\r\n\r\n")
        return int(header.split()[1]), json.loads(body)

    def test_guest_and_revoked_cannot_pay(self):
        with patch.object(self.server.billing, "execute") as execute:
            for route in ("checkout","portal"):
                self.assertEqual(self.request(route, self.pair)[0],401)
            self.assertEqual(self.request("plan",self.pair)[1]["plan"],"Free")
            result = self.login()
            identity = dict(self.pair,session=result["session"])
            self.assertEqual(self.request("checkout", dict(self.second,session=result["session"]))[0],401)
            self.assertEqual(self.request("checkout",identity)[0],409)
            self.accounts.handle("logout",identity,"one")
            self.assertEqual(self.request("checkout",identity)[0],401)
            execute.assert_not_called()

    def test_device_pairing_bound_to_owner_and_code(self):
        action = self.accounts.handle
        flow = action("start", {}, "one")
        for invalid in ("two",""):
            with self.assertRaises(BillingError):
                action("poll",flow,invalid)
        self.assertEqual(action("poll",flow,"one")["status"],"pending")
        for _ in range(5):
            with self.assertRaises(BillingError):
                action("pair",dict(flow,code="wrong"))
        with self.assertRaises(BillingError):
            action("pair",flow)
        action("cancel",flow,"one")
        with self.assertRaises(BillingError):
            action("poll",flow,"one")
        flow = action("start", {}, "one")
        with patch.object(time,"monotonic",return_value=time.monotonic()+301), self.assertRaises(BillingError):
            action("pair",flow)

    def test_legacy_customer_migrates_and_restores_on_device(self):
        with closing(self.server.billing.connect()) as db,db:
            db.execute("INSERT INTO accounts(owner,customer,nonce,paid_until,price) VALUES(?,?,?,?,?)",
                       ("one","cus_existing","nonce",int(time.time())+3600,"price_test"))
        first = self.login()
        with patch.object(time, "monotonic", return_value=time.monotonic()+61):
            second = self.login("two")
        one = dict(self.pair, session=first["session"])
        two = dict(self.second, session=second["session"])
        for identity in (one, two):
            self.assertEqual(self.request("plan",identity)[1]["plan"], "Pro")
        with patch.object(self.server.billing,"execute",return_value={"url":"stub"}) as execute:
            self.assertEqual(self.request("portal",two)[0],200)
            uid = execute.call_args.args[1]
            with closing(self.server.billing.connect()) as db:
                self.assertEqual(db.execute("SELECT customer FROM accounts WHERE owner=?",(uid,)).fetchone()[0],
                                 "cus_existing")
        self.assertEqual(len(self.accounts.handle("devices",one,"one")["devices"]),2)
        self.accounts.handle("revoke",dict(one,device=second["device"]),"one")
        self.assertEqual(self.request("plan",two)[1]["plan"],"Free")
        self.assertEqual(self.request("plan",one)[1]["plan"],"Pro")
        with patch.object(time, "time",return_value=time.time()+auth.SESSION_SECONDS+1):
            self.assertEqual(self.request("portal",one)[0],401)

    def test_devices_share_quota_without_merging_links(self):
        first = self.login()
        with patch.object(time, "monotonic", return_value=time.monotonic()+61):
            second = self.login("two")
        for pair, count in ((self.pair,3),(self.second,2)):
            for i in range(count):
                self.server._register(dict(pair,kind="tunnel",name=str(i)))
        with self.assertRaises(BillingError):
            self.server._register(dict(self.second, kind="tunnel",name="more"))
        self.assertEqual(self.request("plan",dict(self.pair,session=first["session"]))[1]["mapped"],5)
        self.assertEqual(len(self.server._tmate_payloads("two")),2)
        self.assertNotEqual(first["session"],second["session"])

    def test_oauth_state(self):
        handle = self.accounts.handle
        with patch.dict(os.environ,TTYX_GITHUB_ID="client",TTYX_GITHUB_SECRET="secret"):
            flow = handle("start", {}, "one")
            pair = handle("pair",flow)
            browser = dict(ticket=flow["ticket"],browser=pair["browser"])
            opts = handle("oauth",dict(browser,provider="github"))
            self.assertIn("code_challenge_method=S256",opts["url"])
            with patch.object(auth, "oauth_identity") as lookup, self.assertRaises(BillingError):
                handle("oauth-finish",dict(browser,state="wrong",authorization="code"))
            lookup.assert_not_called()
            self.assertEqual(handle("poll",flow,"one")["status"], "pending")


class AccountCliTest(unittest.TestCase):
    def test_upgrade_login_before_checkout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli,"RUN",Path(tmp)), \
             patch.object(cli.time,"sleep"), patch.object(cli.subprocess,"run",return_value=Mock(returncode=0)) as launch, \
             patch.object(cli,"relay") as relay, redirect_stdout(io.StringIO()):
            relay.side_effect = [
                {"agg_key":"group","agg_secret":"secret"},
                {"ticket":"page","poll":"private","code":"01234567","expires_in":300},
                {"status":"pending"},
                {"status":"approved","session":"user-token","display":"Alice"},
                {"signed_in":True,"display":"Alice","mapped":0,"plan":"Free","limit":5},
                {"billing":"test","url":"https://checkout.stripe.com/test","offer":cli.OFFER},
            ]
            cli.start_billing(True)
            self.assertEqual([call.args[0] for call in relay.call_args_list],
                             ["/api/agg/new","/api/auth/start","/api/auth/poll","/api/auth/poll",
                              "/api/billing/plan","/api/billing/checkout"])
            self.assertEqual(relay.call_args.args[1]["session"], "user-token")
            self.assertEqual(relay.call_args.args[1]["offer"], dict(currency="usd",amount=299,interval="month"))
            self.assertEqual(launch.call_count, 2)
            self.assertEqual((Path(tmp)/"account.json").stat().st_mode & 0o777,0o600)
            self.assertNotIn("user-token",(Path(tmp)/"agg_credentials.json").read_text())

    def test_incorrect_offer_does_not_open_stripe(self):
        with patch.object(cli, "authenticated", return_value={"session":"valid"}), \
             patch.object(cli, "plan", return_value=dict(plan="Free", signed_in=True)), \
             patch.object(cli, "relay", return_value=dict(offer={}, url="https://checkout.stripe.com/demo")), \
             patch.object(cli.subprocess, "run") as launch:
            with self.assertRaisesRegex(RuntimeError, "monthly price"):
                cli.start_billing(True)
            launch.assert_not_called()

    def test_no_checkout_on_cancel_or_pro(self):
        with patch.object(cli,"authenticated",return_value=None), patch.object(cli,"relay") as call, \
             patch.object(cli,"login",side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            cli.start_billing(True)
        call.assert_not_called()
        with patch.object(cli,"authenticated",return_value={"session":"ok"}), patch.object(cli,"relay") as call, \
             patch.object(cli,"plan",return_value=dict(plan="Pro",signed_in=True)), redirect_stdout(io.StringIO()):
            cli.start_billing(True)
            call.assert_not_called()

    def test_guest_plan_without_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli,"RUN",Path(tmp)), \
             patch.object(cli,"relay") as relay, patch.object(cli,"local_names",return_value=set()), \
             redirect_stdout(io.StringIO()) as output:
            cli.main("plan")
            self.assertIn("Not signed in",output.getvalue())
            self.assertIn("ttyx Free · Local sessions 0/99 · Remote access 0/5", output.getvalue())
            relay.assert_not_called()
