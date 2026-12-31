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


class RefreshPickerTest(unittest.TestCase):
    def test_multi_select_and_cancel(self):
        import fcntl
        import pty
        import select
        import struct
        import termios
        import time
        program = ("import ttyx_links; "
                   "print('RESULT=' + ','.join(ttyx_links.choose(['api','docs','work'])))")
        for keys, expected in [(b" \x1b[B\x1b[B \r", "api,work"), (b"a\r", "api,docs,work"), (b" q", "")]:
            with self.subTest(keys=keys):
                master, slave = pty.openpty()
                try:
                    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
                    original = termios.tcgetattr(slave)
                    child = subprocess.Popen([sys.executable, "-B", "-c", program], cwd=CLI.parent,
                                             stdin=slave, stdout=slave, stderr=slave)
                    try:
                        out = b""
                        until = time.monotonic() + 5
                        while b"RESULT=" not in out and time.monotonic() < until:
                            if select.select([master], [], [], .1)[0]:
                                out += os.read(master, 8192)
                                if keys and b"Old links" in out:
                                    os.write(master, keys)
                                    keys = None
                        self.assertIn(("RESULT=" + expected + "\r\n").encode(), out)
                        self.assertEqual(child.wait(timeout=2), 0)
                        # macOS may set PENDIN when switching back to canonical mode.
                        flags = termios.ICANON | termios.ECHO | termios.ISIG
                        self.assertEqual(termios.tcgetattr(slave)[3] & flags, original[3] & flags)
                    finally:
                        if child.poll() is None:
                            child.kill()
                            child.wait()
                finally:
                    os.close(slave)
                    os.close(master)
