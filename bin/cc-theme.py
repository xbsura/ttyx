"""Read the local iTerm2 palette and emit only xterm.js color settings."""
import json
import os
from pathlib import Path
import plistlib
import subprocess

ANSI = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")
COLORS = {
    "foreground": "Foreground Color", "background": "Background Color",
    "cursor": "Cursor Color", "cursorAccent": "Cursor Text Color",
    "selectionBackground": "Selection Color", "selectionForeground": "Selected Text Color",
}
for index, name in enumerate(ANSI):
    COLORS[name] = f"Ansi {index} Color"
    COLORS["bright" + name.title()] = f"Ansi {index + 8} Color"


def preferences():
    try:
        content = subprocess.check_output(
            ["/usr/bin/defaults", "export", "com.googlecode.iterm2", "-"],
            stderr=subprocess.DEVNULL, timeout=2)
        return plistlib.loads(content)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError):
        return plistlib.loads((Path.home() / "Library/Preferences/com.googlecode.iterm2.plist").read_bytes())


def system_mode():
    result = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2)
    return "dark" if result.stdout.strip().lower() == b"dark" else "light"


def rgb(color):
    try:
        components = [round(float(color[key + " Component"]) * 255)
                      for key in ("Red", "Green", "Blue")]
    except (TypeError, KeyError, ValueError, OverflowError):
        return None
    return "#" + "".join(f"{min(255, max(0, c)):02x}" for c in components)


def palette(prefs, profile_name, mode):
    profiles = prefs.get("New Bookmarks", [])
    default = prefs.get("Default Bookmark Guid")
    profile = next((p for p in profiles if profile_name and p.get("Name") == profile_name), None)
    if profile is None:
        profile = next((p for p in profiles if default and p.get("Guid") == default),
                       profiles[0] if profiles else {})
    suffix = ""
    if profile.get("Use Separate Colors for Light and Dark Mode") or mode in ("dark", "light"):
        if mode == "auto":
            mode = system_mode()
        suffix = f" ({mode.title()})"
    theme = {}
    for key, field in COLORS.items():
        value = rgb(profile.get(field + suffix)) or rgb(profile.get(field))
        if value:
            theme[key] = value
    if not {"foreground", "background"} <= theme.keys():
        return {}
    return theme


if __name__ == "__main__":
    mode = os.getenv("TTYX_THEME", "auto").lower()
    if mode not in ("auto", "dark", "light"):
        raise SystemExit(1)
    name = os.getenv("TTYX_ITERM_PROFILE") or os.getenv("ITERM_PROFILE")
    try:
        result = palette(preferences(), name, mode)
    except (OSError, subprocess.SubprocessError, plistlib.InvalidFileException, ValueError, TypeError, AttributeError):
        raise SystemExit(1)
    if not result:
        raise SystemExit(1)
    print(json.dumps(result, separators=(",", ":")))
