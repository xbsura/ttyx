"""Exercise native completion through an interactive PTY without running user commands."""
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CompletionTest(unittest.TestCase):
    def run_shell(self, command, setup):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            # A deliberately invalid session name must not be evaluated.
            fixture = home / "tmux"
            fixture.write_text("#!/bin/sh\nprintf '%s\\n' work-tab '$(touch INJECTED)'\n")
            fixture.chmod(0o755)
            for binary in ("ttyx", "cc-term", "ttyx-test-cli"):
                file = home / binary
                file.write_text('#!/bin/sh\nprintf "RESULT=[%s]\\n" "$*"\n')
                file.chmod(0o755)
            env = dict(HOME=tmp, ZDOTDIR=tmp, PATH=tmp+":/bin:/usr/bin", TERM="xterm-256color",
                       HISTFILE="/dev/null", INPUTRC="/dev/null", LC_ALL="C",
                       COMPLETION=str(ROOT/"config/completion.sh"))
            pid, fd = pty.fork()
            if pid == 0:
                os.chdir(tmp)
                os.execve(command[0],command,env)
            def send(line, target):
                os.write(fd, (line+"\n").encode())
                buf = b""
                until = time.monotonic() + 4
                while time.monotonic() < until:
                    if select.select([fd],[],[],0.1)[0]:
                        buf += os.read(fd,8192)
                        if target in buf:
                            return
                self.fail(repr(buf[-300:]))
            try:
                send(setup + 'source "$COMPLETION"; printf "READY=%d\\n" 42', b"READY=42")
                for typed, result in (
                    ("ttyx tok\t", "token"),
                    ("ttyx logi\t", "login"),
                    ("ttyx who\t", "whoami"),
                    ("ttyx devices --r\t", "devices --revoke"),
                    ("ttyx terminals -i\t", "terminals -i"),
                    ("ttyx --terminal gh\t", "--terminal ghostty"),
                    ("ttyx -r wo\t", "-r work-tab"),
                    ("ttyx -f wo\t", "-f work-tab"),
                    ("ttyx -f us\t", "-f user"),
                    ("ttyx work-tab -r\t", "work-tab -r"),
                    ("ttyx -delete wo\t", "-delete work-tab"),
                    ("ttyx --terminal kitty wo\t", "--terminal kitty work-tab"),
                    ("ttyx -server --po\t", "-server --port"),
                    ("ttyx token --d\t", "token --days"),
                    ("ttyx tokens --days 3\t", "tokens --days 30"),
                    ("ttyx work -- ttyx-test-c\t", "work -- ttyx-test-cli"),
                    ("cc-term bil\t", "billing"),
                ):
                    send(typed, ("RESULT=["+result+"]").encode())
                self.assertFalse((home/"INJECTED").exists())
            finally:
                os.close(fd)
                os.kill(pid,signal.SIGKILL)
                os.waitpid(pid,0)

    def test_bash(self):
        self.run_shell(["/bin/bash","--noprofile","--norc","-i"],"")

    @unittest.skipUnless(shutil.which("zsh"), "Zsh unavailable")
    def test_zsh(self):
        for init in ("", "autoload -Uz compinit; compinit -i -D; "):
            with self.subTest(init=init):
                self.run_shell([shutil.which("zsh"),"-fi"],init)
