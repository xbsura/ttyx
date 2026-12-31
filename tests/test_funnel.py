"""Regression tests for mobile access, minimal installs and anonymized usage."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
from ttyx_access import Access
from ttyx_metrics import Metrics, report
import ttyx_plan


class UsageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.metrics = Metrics(Access(self.tmp.name))

    def test_distinct_connections_and_retention(self):
        for day in (100, 101, 107, 108):
            with patch("time.time", return_value=day*86400):
                self.metrics.record("unconnected", "registered")
                if day != 108:
                    for _ in range(3):
                        self.metrics.record("fixture-key", "connected")
                        self.metrics.record("fixture-key", "phone")
        with patch("time.time", return_value=108*86400):
            result = report(self.tmp.name)
            self.assertEqual(result["connected_90d"], 1)
            self.assertEqual(result["unique_installations"], dict(registered=1,connected=1,phone=1))
            self.assertEqual(result["first_connections"], 0)
            for cohort in result["retention_90d"].values():
                self.assertEqual(cohort, {"returned":1, "eligible":1})
        self.assertNotIn(b"fixture-key",self.metrics.path.read_bytes())

    def test_forget_and_expire(self):
        with patch("time.time", return_value=10*86400):
            self.metrics.record("one","connected")
            self.metrics.preference("one",False)
            self.metrics.record("one","connected")
            self.assertEqual(report(self.tmp.name)["connected_90d"],0)
            self.metrics.preference("one",True)
            self.metrics.record("one","connected")
            self.assertEqual(report(self.tmp.name)["connected_90d"],1)
        with patch("time.time", return_value=100*86400):
            self.metrics.record("two","registered")
            self.assertEqual(report(self.tmp.name)["connected_90d"],0)

    def test_public_events_cannot_claim_an_activation(self):
        for bad in [dict(event="connected",source="github"),dict(event="copy",source="secret"),
                    dict(event="visit",source="github",command="secret"), ["copy"]]:
            self.metrics.event(bad)
        self.metrics.event(dict(event="copy",source="github"))
        result = report(self.tmp.name)
        self.assertEqual(result["public_events"],{"github":{"copy":1}})
        self.assertEqual(result["connected_90d"],0)
        self.assertNotIn(b"secret",self.metrics.path.read_bytes())

    def test_opt_out_before_first_use(self):
        with patch.object(ttyx_plan,"RUN",Path(self.tmp.name)), patch.dict(os.environ, CC_PROXY_HOST="ttyd.ink",CC_PROXY_PORT="443"), \
             patch.object(ttyx_plan,"relay",return_value={"agg_key":"demo","agg_secret":"example"}) as relay:
            ttyx_plan.main("stats","off")
            relay.assert_not_called()
            ttyx_plan.credentials(True)
            self.assertEqual(relay.call_args.args[1]["action"],"stats")
            self.assertFalse(relay.call_args.args[1]["enabled"])


class SetupTest(unittest.TestCase):
    def test_lean_dependencies(self):
        s=(ROOT/"install.sh").read_text()
        snippet=s[s.index("FORMULAE=("):s.index("present=0")]
        for extra in ("false","true"):
            out=subprocess.check_output(["/bin/bash","-c",snippet+'echo "${FORMULAE[@]}"'],
                                        env=dict(os.environ,extras=extra),text=True)
            self.assertTrue({"ttyd","tmux","qrencode"}.issubset(out.split()))
            self.assertEqual("lazygit" in out,extra=="true")
    def test_mode_requires_remote_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            config=Path(tmp)/".ttyx/config"
            config.mkdir(parents=True)
            (config/"bash_profile").touch()
            for args in [["work","--read-only"],["-r","--writable","--read-only"]]:
                result=subprocess.run([ROOT/"bin/ttyx",*args],env=dict(os.environ,HOME=tmp),capture_output=True)
                self.assertEqual(result.returncode,2)
