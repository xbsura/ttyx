"""Configure optional ttyx identity providers from a private administrator terminal."""
import argparse
from getpass import getpass
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile

FIELDS = {"github": ("ID", "SECRET"), "google": ("ID", "SECRET"),
          "smtp": ("HOST", "PORT", "FROM", "USER", "PASSWORD")}


def configure(provider, path):
    prefix = "TTYX_" + provider.upper() + "_"
    settings = path.read_text().splitlines() if path.exists() else []
    settings = [line for line in settings if not line.startswith(prefix)]
    for key in FIELDS[provider]:
        value = getpass(prefix + key + " (hidden) ").strip()
        if not value or any(c in value for c in ("'", "\n", "\r", "\0")):
            raise SystemExit("Empty or invalid field. No settings changed.")
        if key == "PORT" and (not value.isdecimal() or not 1 <= int(value) <= 65535):
            raise SystemExit("Invalid SMTP port. No settings changed.")
        settings.append(f"{prefix}{key}='{value}'")
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        f.write("\n".join(settings)+"\n")
    os.replace(f.name, path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=FIELDS)
    args = parser.parse_args()
    if os.geteuid() or not os.isatty(0):
        raise SystemExit("Use a private root terminal.")
    configure(args.provider, Path("/etc/ttyx/login.env"))
    subprocess.run(["systemctl", "restart", "cc-term-proxy"], check=True)
    print("Settings saved. Verify sign-in on your Mac with ttyx login.")
