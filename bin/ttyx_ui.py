"""Small, terminal-aware styles for ttyx reports. Leave the user's background alone."""
import os
import shutil
import sys

# Accent colors in the same order for each theme. Keep unrecognized terminals
# in the middle of the luminance range, with normal foreground for data.
PALETTES = {
    "dark": (49, 141, 212, 111, 246),
    "light": (30, 97, 125, 25, 241),
    "auto": (30, 98, 168, 32, 244),
}


def theme():
    choice = os.getenv("TTYX_THEME", "auto").lower()
    if choice in ("light", "dark"):
        return choice
    background = os.getenv("COLORFGBG", "").split(";")[-1]
    if background in ("7", "15"):
        return "light"
    if background in ("0", "8"):
        return "dark"
    return "auto"


class Console:
    def __init__(self):
        self.width = min(90, shutil.get_terminal_size().columns)
        self.color = sys.stdout.isatty() and os.getenv("TERM") != "dumb" and not os.getenv("NO_COLOR")
        self.colors = dict(zip(("mint", "violet", "pink", "blue", "muted"), PALETTES[theme()]))

    def paint(self, text, tone=None, bold=False):
        if not self.color:
            return text
        prefix = "\033[1m" if bold else ""
        if tone:
            prefix += f"\033[38;5;{self.colors[tone]}m"
        return prefix + text + "\033[0m"

    def header(self, title, detail=""):
        p = self.paint
        print()
        left = "  " + p("▰▰", "mint") + p("▰", "pink") + "  " + p("ttyx", bold=True) + "  /  " + title
        space = self.width - len("  ▰▰▰  ttyx  /  ") - len(title) - len(detail) - 2
        if detail:
            left += (" " * space if space >= 2 else "\n  ") + p(detail, "muted")
        print(left)
        print()
