import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "bin" / "ttyx"


class RemoteLinksTest(unittest.TestCase):
    def test_repeated_lookup_prints_both_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".ttyx"
            for name in ("config", "run", "venv/bin"):
                (home / name).mkdir(parents=True)
            (home / "config/bash_profile").touch()
            (home / "venv/bin/python").symlink_to(sys.executable)
            tmux = Path(tmp) / "tmux"
            tmux.write_text('#!/bin/bash\ncase "$3" in display-message) echo work;; refresh-client) exit 0;; *) exit 1;; esac\n')
            tmux.chmod(0o755)
            suffix = hashlib.sha1(b"work").hexdigest()[:8]
            meta = home / "run" / f"ttyd-work-{suffix}.json"
            saved = json.dumps({"pid": os.getpid(), "agg_key": "group", "proxy_path": "/group/session/"})
            meta.write_text(saved)
            env = dict(os.environ, HOME=tmp, TMUX="fixture", PATH=tmp+":"+os.environ["PATH"],
                       CC_PROXY_HOST="relay.example")
            for port, origin in [("443", "https://relay.example"), ("9999", "http://relay.example:9999")]:
                env["CC_PROXY_PORT"] = port
                for _ in range(2):
                    output = subprocess.check_output([str(CLI), "-r"], env=env, text=True, timeout=5)
                    plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
                    self.assertIn("Already registered: work", plain)
                    self.assertEqual(plain.split()[-4:], ["URL:", origin+"/group/session/", "Aggregate:", origin+"/group"])
                    self.assertEqual(meta.read_text(), saved)
