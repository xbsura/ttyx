"""The hosted plan and language entry points must match the shipped client."""
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import ttyx_billing as billing


class SiteTest(unittest.TestCase):
    def test_offer_matches_product_copy(self):
        price = f"US${billing.MONTHLY_CENTS / 100:.2f}"
        self.assertEqual(billing.OFFER, {"amount": 299, "currency": "usd", "interval": "month"})
        self.assertIn(price, subprocess.check_output([ROOT / "bin/ttyx", "-h"], text=True))
        for name in ("README.md", "README.zh-CN.md", "config/homepage/index.html", "config/homepage/docs.html"):
            with self.subTest(name=name):
                text = (ROOT / name).read_text()
                self.assertIn(price, text)
                self.assertIn(billing.SUBSCRIPTION_NAME, text)

    def test_all_doc_links_work_in_both_languages(self):
        docs = (ROOT / "config/homepage/docs.html").read_text()
        english, chinese = docs.split('<template id="zh-docs">')
        anchors = set(re.findall(r'href="#([a-z-]+)"', english))
        anchors.update(re.findall(r'href="/docs#([a-z-]+)"', (ROOT / "config/homepage/index.html").read_text()))
        for content in (english, chinese):
            self.assertTrue(anchors.issubset(set(re.findall(r'id="([a-z-]+)"', content))))
