from contextlib import redirect_stdout
import io
import hashlib
import hmac
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import ttyx_billing as billing
import ttyx_plan as client

ENV = {"TTYX_STRIPE_KEY":"rk_test_fixture", "TTYX_STRIPE_WEBHOOK_SECRET":"whsec_fixture",
       "TTYX_STRIPE_PRICE":"price_fixture", "TTYX_STRIPE_MODE":"test", "TTYX_HOSTED":"1"}
PRICE = {"id":"price_fixture", "livemode":False, "currency":"usd", "unit_amount":299,
         "active":True, "recurring":{"interval":"month", "interval_count":1,"usage_type":"licensed"}}


class PlansTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        env = patch.dict(os.environ,ENV)
        env.start()
        self.addCleanup(env.stop)
        self.owner = "test-group"
        Path(tmp.name,"agg_keys.json").write_text(json.dumps({self.owner:"private", "other":"another"}))
        self.server = runpy.run_path(str(ROOT/"bin/cc-proxy-server.py"))["ProxyServer"](
            0,"",str(ROOT/"config/ttyd/index.html"),tmp.name)
        self.store = self.server.billing
        self.args = dict(agg_key=self.owner,agg_secret="private",kind="tunnel")
        self.until = int(time.time())+30*86400
        self.items = []
        self.checkouts = []
        self.store.api = self.stripe

    def stripe(self,path,fields=None,idem=None):
        if path=="prices/price_fixture":
            return PRICE
        if path=="customers":
            return {"id":"cus_example"}
        if path.startswith("subscriptions?"):
            return {"data":self.items}
        if path=="billing_portal/sessions":
            self.assertEqual(fields["locale"], "auto")
            self.assertEqual(fields["customer"],"cus_example")
            return {"url":"https://billing.stripe.com/example"}
        if path=="checkout/sessions":
            self.assertEqual(fields["mode"],"subscription")
            self.assertEqual(fields["locale"],"auto")
            self.assertEqual(fields["line_items[0][price]"],PRICE["id"])
            self.assertEqual(fields["line_items[0][quantity]"],1)
            self.assertNotIn(self.owner,str(fields))
            self.checkouts.append(idem)
        elif path!="checkout/sessions/cs_example?expand[]=line_items":
            self.fail(path)
        return {"id":"cs_example","url":"https://checkout.stripe.com/example","status":"open",
                "mode":"subscription","customer":"cus_example",
                "line_items":{"data":[{"quantity":1,"price":dict(PRICE)}]}}

    def signed(self, event_id, event_type="invoice.paid", offset=0):
        raw = json.dumps({"id":event_id,"livemode":False,"type":event_type,
                          "data":{"object":{"customer":"cus_example"}}}).encode()
        stamp = str(int(time.time())+offset)
        sig = hmac.new(b"whsec_fixture",stamp.encode()+b"."+raw,hashlib.sha256).hexdigest()
        return raw, f"t={stamp},v1={sig}"

    def pay(self):
        self.store.execute("checkout",self.owner)
        self.items = [{"customer":"cus_example", "status":"active","latest_invoice":{"status":"paid"},
                       "items":{"data":[{"price":PRICE,"quantity":1,"current_period_end":self.until}]}}]
        self.store.execute("webhook","",*self.signed("evt_paid"))

    def test_free_and_pro_limits(self):
        reg = self.server._register
        for i in range(5):
            reg(dict(self.args,name=str(i)))
        reg(dict(self.args,name="2"))
        with self.assertRaises(billing.BillingError) as ctx:
            reg(dict(self.args,name="5",plan="Pro",limit=99))
        self.assertEqual(ctx.exception.status,429)
        self.assertIn("Remote access limit reached (5 sessions)", str(ctx.exception))
        reg(dict(self.args,agg_key="other",agg_secret="another",name="0"))
        self.pay()
        for i in range(5,99):
            reg(dict(self.args,name=str(i)))
        with self.assertRaises(billing.BillingError) as ctx:
            reg(dict(self.args,name="100th"))
        self.assertEqual(ctx.exception.status,429)
        self.assertIn("Remote access limit reached (99 sessions)", str(ctx.exception))
        self.assertEqual(len(self.server._mapping_names(self.owner)),99)
        self.assertEqual(len(self.server._mapping_names("other")),1)
        self.assertEqual(billing.Billing(self.root).plan(self.owner)["limit"],99)

    def test_authenticated_only(self):
        for bad in [dict(self.args,agg_secret=None),dict(self.args,agg_secret="no"),dict(self.args,kind="backend")]:
            with self.assertRaises(billing.BillingError):
                self.server._register(dict(bad,name="work"))
        self.server._register(dict(self.args,name="work",password="pass",username="user"))
        self.assertNotIn("password",self.server._tmate_payloads(self.owner)[0])

    def test_price_change_does_not_reuse_stale_checkout(self):
        original = self.store.execute("checkout", self.owner)
        self.assertEqual(original["offer"], {"currency":"usd","amount":299,"interval":"month"})
        def previous(path, *args):
            res = self.stripe(path, *args)
            if path.startswith("checkout/sessions/"):
                res["line_items"]["data"][0]["price"]["id"] = "price_old"
                res["url"] = "https://checkout.stripe.com/expired-price"
            return res
        self.store.api = previous
        self.assertEqual(self.store.execute("checkout", self.owner)["url"], original["url"])
        self.assertEqual(len(set(self.checkouts)), 2)
        self.assertFalse(self.store.valid_price(dict(PRICE, currency="eur")))
        self.assertFalse(self.store.valid_price(dict(PRICE, unit_amount=300)))

    def test_checkout_and_expiry(self):
        first = self.store.execute("checkout",self.owner)
        self.assertEqual(first,self.store.execute("checkout",self.owner))
        self.assertEqual(len(self.checkouts),1)
        self.assertEqual(self.store.plan(self.owner)["limit"],5)
        self.pay()
        self.assertEqual(self.store.plan(self.owner)["limit"],99)
        self.assertEqual(self.store.plan("other")["limit"],5)
        with self.assertRaises(billing.BillingError):
            self.store.execute("checkout",self.owner)
        self.assertIn("billing.stripe.com",self.store.execute("portal",self.owner)["url"])
        with patch.object(time,"time",return_value=self.until+1):
            self.assertEqual(self.store.plan(self.owner)["limit"],5)
        self.items[0]["status"]="canceled"
        self.store.execute("webhook","",*self.signed("evt_deleted","customer.subscription.deleted"))
        self.store.execute("webhook","",*self.signed("evt_paid"))
        self.assertEqual(self.store.plan(self.owner)["limit"],5)
        self.store.execute("webhook","",*self.signed("evt_late","checkout.session.completed"))
        self.assertEqual(self.store.plan(self.owner)["limit"],5)

    def test_failed_payment_invalid_signature_and_wrong_price(self):
        self.pay()
        self.items[0]["latest_invoice"]["status"]="open"
        raw,sig = self.signed("evt_open")
        with self.assertRaises(billing.BillingError):
            self.store.execute("webhook","",raw+b" ",sig)
        with self.assertRaises(billing.BillingError):
            self.store.execute("webhook","",*self.signed("old",offset=-600))
        self.assertEqual(self.store.plan(self.owner)["limit"],99)
        self.store.execute("webhook","",raw,sig)
        self.assertEqual(self.store.plan(self.owner)["limit"],5)
        self.items[0]["latest_invoice"]["status"]="paid"
        self.items[0]["items"]["data"][0]["price"]=dict(PRICE,unit_amount=99)
        self.store.execute("webhook","",*self.signed("evt_other_price"))
        self.assertEqual(self.store.plan(self.owner)["limit"],5)

    def test_missing_config_does_not_charge(self):
        with patch.dict(os.environ, {"TTYX_STRIPE_KEY":""}):
            service = billing.Billing(self.root)
            self.assertEqual(service.plan(self.owner)["billing"],"off")
            with self.assertRaises(billing.BillingError) as ctx:
                service.execute("checkout", self.owner)
            self.assertEqual(ctx.exception.status,503)

    def test_local_limit_and_reattach(self):
        with patch.object(client, "plan", side_effect=AssertionError("local sessions must work offline")):
            for count in (0, 5, 98):
                client.allow_new({str(i) for i in range(count)}, "new")
            full = {str(i) for i in range(99)}
            client.allow_new(full, "2")
            with self.assertRaisesRegex(RuntimeError, "Local session limit reached .*99"):
                client.allow_new(full, "new")

    def test_local_and_remote_usage_are_independent(self):
        for name, remote, limit, expected in [
            ("Free", 5, 5, "5/5"), ("Free", None, 5, "offline"), ("Pro", 12, 99, "12/99")
        ]:
            with self.subTest(name=name, remote=remote):
                data = dict(plan=name, mapped=remote, limit=limit, signed_in=True, display="test")
                with patch.object(client, "plan", return_value=data), \
                     patch.object(client, "local_names", return_value=set(range(8))), \
                     redirect_stdout(io.StringIO()) as output:
                    client.main("plan")
                self.assertIn(f"ttyx {name} · Local sessions 8/99 · Remote access {expected}", output.getvalue())
