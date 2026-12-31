from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

theme = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/cc-theme.py"))
palette = theme["palette"]


def gray(n):
    return {key + " Component": n/255 for key in ("Red", "Green", "Blue")}


class ThemeTest(unittest.TestCase):
    def setUp(self):
        profile = {field: gray(i) for i, field in enumerate(theme["COLORS"].values())}
        profile.update({"Guid":"p", "Name":"Main", "Use Separate Colors for Light and Dark Mode":True,
                        "Background Color (Dark)":gray(20), "Background Color (Light)":gray(250),
                        "Custom Command":"private"})
        self.prefs = {"Default Bookmark Guid":"p", "New Bookmarks":[
            {"Name":"Other", "Background Color":gray(60), "Foreground Color":gray(240)}, profile]}

    def test_follow_appearance(self):
        for mode, color in [("dark","#141414"),("light","#fafafa")]:
            with patch.dict(palette.__globals__, system_mode=lambda:mode):
                result = palette(self.prefs, None, "auto")
                self.assertEqual(result["background"],color)
                self.assertEqual(set(result),set(theme["COLORS"]))
                self.assertEqual(len(result),22)
                self.assertEqual(result["selectionBackground"],"#040404")
                self.assertEqual(result["brightWhite"],"#151515")

    def test_named_and_missing(self):
        self.assertEqual(palette(self.prefs,"Other","auto")["background"],"#3c3c3c")
        self.assertEqual(palette(self.prefs,"Unknown","dark")["background"],"#141414")
        self.assertFalse(palette({},None,"light"))
        self.assertFalse(palette({"New Bookmarks":[{"Background Color":gray(20)}]},None,"light"))
