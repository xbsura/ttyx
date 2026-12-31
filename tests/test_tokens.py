import errno
import json
import os
import pty
import re
import select
from pathlib import Path
import subprocess
from datetime import datetime, timedelta
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "bin/ttyx"


class UsageTest(unittest.TestCase):
    def test_compatibility(self):
        help_text = subprocess.check_output([str(CLI), "-h"])
        self.assertIn(b"ttyx token ", help_text)
        self.assertEqual(help_text, subprocess.check_output([str(CLI.with_name("cc-term")), "-h"]))

    def test_counts(self):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home, CC_HOME=home, CODEX_HOME=home+"/codex",
                       CLAUDE_CONFIG_DIR=home+"/claude", PI_CODING_AGENT_DIR=home+"/pi")
            def write(path, rows):
                f = Path(home, path)
                f.parent.mkdir(parents=True)
                with f.open("w") as out:
                    for row in rows:
                        print(json.dumps({"timestamp":datetime.now().isoformat(), **row}), file=out)
                    out.write('{"usage":')
            totals = dict(input_tokens=120, cached_input_tokens=30, output_tokens=12, reasoning_output_tokens=8)
            codex = {"payload":{"type":"token_count","info":{"last_token_usage":totals,"total_token_usage":totals}}}
            write("codex/sessions/test.jsonl", [codex, codex])
            claude = {"message":{"role":"assistant","id":"m","usage":{"input_tokens":2,"output_tokens":4,
                      "cache_read_input_tokens":8,"cache_creation_input_tokens":1}}}
            write("claude/projects/app/session.jsonl", [claude,claude])
            pi = {"message":{"role":"assistant","usage":{"input":1,"output":2,"cacheRead":3,"cacheWrite":4}}}
            write("pi/sessions/demo.jsonl", [pi,dict(pi,timestamp=(datetime.now()-timedelta(days=3)).isoformat())])
            result = json.loads(subprocess.check_output([str(CLI),"token","--json"],env=env))
            self.assertEqual(result["from"], datetime.now().date().isoformat())
            self.assertEqual(result["through"], result["from"])
            self.assertEqual(result, json.loads(subprocess.check_output([str(CLI),"tokens","--days","1","--json"],env=env)))
            self.assertEqual(result["tools"]["claude"], dict(input=2, output=4, cached=8, written=1))
            self.assertEqual(result["tools"]["pi"], dict(input=1, output=2, cached=3, written=4))
            self.assertEqual(result["tools"]["codex"]["input"],90)
            self.assertEqual(result["total"],132+15+10)
            self.assertEqual(sum(result["daily"].values()),result["total"])

            week = json.loads(subprocess.check_output([str(CLI),"token","--days","7","--json"],env=env))
            self.assertEqual(week["total"], result["total"] + 10)
            self.assertEqual(len(week["daily_breakdown"]), 7)
            self.assertEqual(week["daily_breakdown"][week["through"]], dict(input=93, output=18, cached=41, written=5))
            for date, row in week["daily_breakdown"].items():
                self.assertEqual(sum(row.values()), week["daily"].get(date, 0))
            self.assertEqual(sum(week["daily"].values()), week["total"])
            out = subprocess.check_output([str(CLI),"token","--days","7"],env=dict(env,COLUMNS="80"),text=True)
            agent_header = next(line for line in out.splitlines() if line.strip().startswith("Agent "))
            date_header = next(line for line in out.splitlines() if line.strip().startswith("Date "))
            self.assertEqual(agent_header.index("Input"), date_header.index("Input"))
            self.assertEqual(agent_header.split()[1:], date_header.split()[1:])
            report = " ".join(out.split("Daily totals")[1].split())
            self.assertIn(week["from"]+" 0 0 0 0 0",report)
            self.assertIn(week["through"]+" 93 18 41 5 157",report)
            self.assertIn("Total 94 20 44 9 167",report)
            self.assertIn("Token trend Peak 157",report)
            self.assertEqual(report.count("●"),7)
            self.assertRegex(report,r"[\u2801-\u28ff]")
            self.assertLessEqual(max(map(len,out.splitlines())),80)
            plain = subprocess.check_output([str(CLI),"token"],env=dict(env,COLUMNS="80"),text=True)
            self.assertNotIn("\033", plain)
            self.assertNotIn("Daily totals", plain)
            self.assertNotIn("Token trend", plain)
            self.assertIn("Today", plain)
            self.assertIn("Agent Input Output Cache read Cache write Total", " ".join(plain.split()))
            self.assertIn("Claude Code 2 4 8 1 15", " ".join(plain.split()))
            self.assertIn("Total 93 18 41 5 157", " ".join(plain.split()))
            self.assertEqual(plain.count("Codex"),1)
            self.assertEqual(plain.count("Claude Code"),1)
            self.assertEqual(plain.count("Pi"),1)
            self.assertLessEqual(max(map(len,plain.splitlines())),80)
            for bg, color in [("0;15", "30"), ("15;0", "49"), ("", "30")]:
                with self.subTest(bg=bg):
                    ttyenv = dict(env, TERM="xterm-256color", COLORFGBG=bg, TTYX_THEME="auto", NO_COLOR="", COLUMNS="80")
                    raw = self.capture_tty(ttyenv)
                    self.assertIn(f"\033[38;5;{color}m",raw)
                    self.assertEqual(re.sub(r"\x1b\[[0-9;]*m","",raw),plain)
                    self.assertEqual(self.capture_tty(dict(ttyenv,NO_COLOR="1")),plain)
                    self.assertEqual(json.loads(self.capture_tty(ttyenv, "--json")),result)
                    chart = self.capture_tty(ttyenv, "--days", "7")
                    self.assertEqual(re.sub(r"\x1b\[[0-9;]*m","",chart),out)
                    self.assertEqual(self.capture_tty(dict(ttyenv,NO_COLOR="1"), "--days", "7"),out)

    def test_narrow_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "projects")
            folder.mkdir()
            usage = dict(input_tokens=104264, output_tokens=40832,
                         cache_read_input_tokens=901254, cache_creation_input_tokens=21808)
            row = dict(timestamp=datetime.now().isoformat(), message=dict(role="assistant", usage=usage))
            (folder / "test.jsonl").write_text(json.dumps(row))
            env = dict(os.environ, HOME=tmp, CODEX_HOME=tmp, CLAUDE_CONFIG_DIR=tmp, PI_CODING_AGENT_DIR=tmp)
            for width in (40, 60, 80):
                text = subprocess.check_output([str(CLI), "token"], env=dict(env, COLUMNS=str(width)), text=True)
                self.assertLessEqual(max(map(len, text.splitlines())), width)
                self.assertEqual(text.count("Claude"), 1)
                for period in (2, 7, 30, 365):
                    chart = subprocess.check_output([str(CLI), "token", "--days", str(period)], env=dict(env, COLUMNS=str(width)), text=True)
                    self.assertIn("Token trend", chart)
                    self.assertLessEqual(max(map(len,chart.splitlines())),width)
                    self.assertGreaterEqual(len(chart.strip().splitlines()[-1].split()), 2)
            data = json.loads(subprocess.check_output([str(CLI), "token", "--json"], env=dict(env, COLUMNS="40")))
            self.assertEqual(data["total"], sum(usage.values()))

    def capture_tty(self, env, *args):
        master, slave = pty.openpty()
        with subprocess.Popen([str(CLI), "token", *args], env=env, stdout=slave) as proc:
            os.close(slave)
            try:
                output = bytearray()
                while select.select([master], [], [], 5)[0]:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    output.extend(chunk)
                self.assertEqual(proc.wait(timeout=2), 0)
                return output.decode().replace("\r\n","\n")
            finally:
                os.close(master)
                if proc.poll() is None:
                    proc.kill()

    def test_no_activity(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, HOME=tmp, CODEX_HOME=tmp, CLAUDE_CONFIG_DIR=tmp, PI_CODING_AGENT_DIR=tmp)
            out = subprocess.check_output([str(CLI), "token"], env=env, text=True)
            self.assertIn("No token usage recorded", out)
