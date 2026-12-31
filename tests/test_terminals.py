import contextlib
import io
import os
import subprocess
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import ttyx_terminal as terminal


class TerminalTest(unittest.TestCase):
    def test_detect_and_override(self):
        with patch.object(terminal, "find_app", return_value="/Applications/Example.app"), patch.dict(os.environ, {}, clear=True):
            for source, wanted in [("Apple_Terminal","terminal"), ("iTerm.app","iterm2"),
                                   ("ghostty","ghostty"), ("WezTerm","wezterm"), ("unknown","iterm2")]:
                os.environ["TERM_PROGRAM"] = source
                self.assertEqual(terminal.select(), wanted)
            os.environ["KITTY_WINDOW_ID"] = "1"
            self.assertEqual(terminal.select(),"kitty")
            os.environ["TTYX_TERMINAL"] = "alacritty"
            self.assertEqual(terminal.select(),"alacritty")

    def test_missing_and_fallback(self):
        with patch.object(terminal, "find_app", side_effect=lambda k: k=="terminal"), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(terminal.select(),"terminal")
            os.environ["TTYX_TERMINAL"]="kitty"
            with self.assertRaises(ValueError):
                terminal.select()
            os.environ["TTYX_TERMINAL"]="not-an-app"
            with self.assertRaises(ValueError):
                terminal.select()

    def test_attach_commands(self):
        with patch.object(terminal, "find_app", return_value="/Applications/Name.app"), \
             patch.object(terminal.shutil, "which", return_value="/opt/homebrew/bin/tmux"), \
             patch.dict(os.environ, {}, clear=True):
            attach=["/opt/homebrew/bin/tmux", "-L","cc-term","attach-session","-t","=work"]
            for key, flags in [("ghostty",["-e"]),("alacritty",["-e"]),("kitty",[]),
                               ("wezterm",["start","--always-new-process","--"])]:
                cmd=terminal.launch_args(key,"work")
                self.assertEqual(cmd, ["/usr/bin/open","-n","-a","/Applications/Name.app","--args",*flags,*attach])
            self.assertEqual(terminal.launch_args("iterm2","work")[-1]," ".join(attach))
            script=Path(terminal.launch_args("terminal","work")[-1])
            self.addCleanup(script.unlink, missing_ok=True)
            self.assertEqual(script.stat().st_mode & 0o777,0o700)
            self.assertIn("exec "+" ".join(attach),script.read_text())
            with self.assertRaises(ValueError):
                terminal.launch_args("terminal","bad;name")

    def test_path_only(self):
        with patch.object(terminal,"find_app",return_value="/opt/bin/kitty"), \
             patch.object(terminal.shutil,"which",return_value="/bin/tmux"), patch.dict(os.environ,{},clear=True):
            self.assertEqual(terminal.launch_args("kitty","work")[:2],["/opt/bin/kitty","/bin/tmux"])


    def test_install_only_missing_casks(self):
        installed = {"iterm2", "wezterm"}
        def install(cmd, **kwargs):
            self.assertEqual(cmd[:3], ["/tools/brew", "install", "--cask"])
            self.assertNotIn("HOMEBREW_ASK", kwargs["env"])
            self.assertEqual(kwargs["env"]["HOMEBREW_NO_ASK"], "1")
            installed.add(cmd[-1])
            return subprocess.CompletedProcess(cmd, 0)
        with patch.object(terminal, "find_app", side_effect=installed.__contains__), \
             patch.object(terminal.shutil, "which", return_value="/tools/brew"), \
             patch.object(terminal.subprocess, "run", side_effect=install) as brew, \
             patch.dict(os.environ, {"HOMEBREW_ASK":"1"}), contextlib.redirect_stdout(io.StringIO()) as output:
            terminal.main("list")
            brew.assert_not_called()
            self.assertIn("ttyx terminals -i", output.getvalue())
            terminal.main("list", "-i")
            terminal.main("list", "-i")
            self.assertEqual([c.args[0][-1] for c in brew.call_args_list], ["ghostty", "kitty", "alacritty"])
            self.assertNotIn("terminal", installed)

    def test_install_reports_unavailable_app(self):
        with patch.object(terminal, "find_app", side_effect=lambda k:k != "kitty"), \
             patch.object(terminal.shutil, "which", return_value="/tools/brew"), \
             patch.object(terminal.subprocess, "run", return_value=subprocess.CompletedProcess([],1,"brew error")), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaisesRegex(ValueError, "Still missing: kitty"):
                terminal.main("list", "-i")
            self.assertIn("brew error", errors.getvalue())


class LiveCatalogTest(unittest.TestCase):
    def setUp(self):
        catalog = patch.dict(os.environ, TTYX_STRIPE_PRODUCT="prod_fixture", TTYX_STRIPE_PRICE="price_fixture")
        catalog.start()
        self.addCleanup(catalog.stop)

    def test_missing_catalog_never_creates_live_products(self):
        with patch.dict(os.environ, TTYX_STRIPE_PRODUCT="", TTYX_STRIPE_PRICE=""):
            source = runpy.run_path(str(ROOT/"deploy/setup-stripe.py"))
        with patch.dict(source["provision"].__globals__, stripe_request=lambda *args: self.fail("API call")):
            with self.assertRaisesRegex(ValueError, "existing live IDs"):
                source["provision"]("live", "rk_live_fixture", "rk_live_fixture")

    def test_setup_reuses_existing_price(self):
        source=runpy.run_path(str(ROOT/"deploy/setup-stripe.py"))
        calls=[]
        def checkout_config(key,path,*args):
            calls.append(path)
            if path=="prices/"+source["LIVE_PRICE"]:
                return dict(id=source["LIVE_PRICE"],product=source["LIVE_PRODUCT"],active=True,
                            livemode=True,currency="usd",unit_amount=299,
                            recurring=dict(interval="month",interval_count=1,usage_type="licensed"))
            if path=="billing_portal/configurations":
                return {"id":"bpc_example"}
            if path=="webhook_endpoints":
                return {"secret":"whsec_fixture"}
            self.fail(path)
        with patch.dict(source["provision"].__globals__,stripe_request=checkout_config):
            config=source["provision"]("live","rk_live_fixture","rk_live_fixture")
        self.assertNotIn("prices",calls)
        self.assertEqual(config["TTYX_STRIPE_PRICE"],source["LIVE_PRICE"])

    def test_existing_endpoint_uses_only_restricted_access(self):
        source = runpy.run_path(str(ROOT/"deploy/setup-stripe.py"))
        calls = []
        def fake(key, path, *args):
            calls.append(path)
            if path == "prices/" + source["LIVE_PRICE"]:
                return dict(id=source["LIVE_PRICE"], product=source["LIVE_PRODUCT"], active=True,
                            livemode=True, currency="usd", unit_amount=299,
                            recurring=dict(interval="month", interval_count=1, usage_type="licensed"))
            if path == "billing_portal/configurations":
                return {"id":"bpc_example"}
            self.fail(path)
        with patch.dict(source["provision"].__globals__, stripe_request=fake):
            config = source["provision"]("live","rk_live_example","rk_live_example","whsec_example")
            self.assertEqual(config["TTYX_STRIPE_WEBHOOK_SECRET"], "whsec_example")
            self.assertNotIn("webhook_endpoints", calls)
            with self.assertRaises(ValueError):
                source["provision"]("live","rk_live_example","rk_live_example","")
