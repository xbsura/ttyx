"""Build a self-contained, inspectable macOS installer from the release files."""
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parent.parent
paths = subprocess.check_output(
    ["git", "ls-files", "--", "bin", "config", "install.sh", "LICENSE"],
    cwd=root, text=True
).splitlines()
paths = sorted(set([p for p in paths if (root / p).is_file()] + ["config/homepage/login.html", "config/completion.sh", "bin/ttyx_auth.py", "bin/ttyx-ui.sh", "bin/ttyx_ui.py", "bin/ttyx_terminal.py", "bin/ttyx_plan.py", "bin/ttyx_billing.py", "bin/cc-theme.py", "bin/cc-tokens.py", "bin/ttyx"]))
print("""#!/bin/bash
set -euo pipefail
[[ $(uname -s) == Darwin ]] || { echo 'ttyx requires macOS' >&2; exit 1; }
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cd "$stage"
mkdir -p bin config/{homepage,remote,ttyd}""")
for name in paths:
    path = root / name
    if path.is_symlink() or not all(c.isalnum() or c in "._-/" for c in name):
        sys.exit(f"Invalid release file: {name}")
    body = path.read_text()
    if "CC_TERM_SOURCE_EOF" in body:
        sys.exit("Installer delimiter collision")
    print(f"cat > '{name}' <<'CC_TERM_SOURCE_EOF'")
    print(body, end="" if body.endswith("\n") else "\n")
    print("CC_TERM_SOURCE_EOF")
print("""chmod +x bin/ttyx bin/cc-term bin/_cc-term-core
bash ./install.sh "$@"
""")
