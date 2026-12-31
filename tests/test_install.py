"""Test dependency detection with a fake Homebrew prefix and no terminal."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class InstallerTest(unittest.TestCase):
    def test_python_and_unattended_install(self):
        installer = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
        setup = installer[installer.index("unset HOMEBREW_ASK"):installer.index("# 3.2 Create")]
        # Keep the real package checks, but simulate a missing formula and a private prefix.
        setup = setup.replace("FORMULAE=(bash ", "FORMULAE=(cc-term-test-missing bash ")
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            (prefix / "bin").mkdir()
            (prefix / "bin/brew").touch(mode=0o755)
            for layout in ("opt/python@3.12/libexec/bin/python3", "bin/python3.12", "bin/python3", None):
                with self.subTest(layout=layout):
                    if layout:
                        exe = prefix / layout
                        exe.parent.mkdir(parents=True, exist_ok=True)
                        exe.symlink_to(sys.executable)
                    script = """
set -euo pipefail
FORCE_INSTALL=false
run_step() { "$@"; }
progress() { :; }
stage() { :; }
complete_stage() { :; }
warn() { exit 9; }
fail() { exit 10; }
brew_run() {
    case "$1" in
        --prefix) echo "$TEST_ROOT" ;;
        install)
            [[ "$HOMEBREW_NO_ASK" == 1 && -z "${HOMEBREW_ASK:-}" ]] || exit 8
            echo "$2"
            if [[ "$2" == python ]]; then
                ln -s "$TEST_PYTHON" "$TEST_ROOT/bin/python3"
            fi ;;
    esac
}
""" + setup + '\n"$BREW_PYTHON3" -c "import ssl, venv"'
                    env = dict(os.environ, PATH=tmp+"/bin:"+os.environ["PATH"], TEST_ROOT=tmp,
                               TEST_PYTHON=sys.executable, HOMEBREW_ASK="1")
                    result = subprocess.check_output(["/bin/bash","-c",script], env=env,
                                                     stdin=subprocess.DEVNULL, text=True)
                    self.assertIn("cc-term-test-missing", result.splitlines())
                    self.assertEqual("python" in result.splitlines(), layout is None)
                    if layout:
                        exe.unlink()

class SetupExperienceTest(unittest.TestCase):
    root = Path(__file__).resolve().parents[1]

    def test_groups_and_plain_output(self):
        for arg in ("-h", "-hh"):
            output = subprocess.check_output([self.root/"bin/ttyx",arg],text=True,
                                             env=dict(os.environ,NO_COLOR="1",COLUMNS="80"))
            self.assertNotIn("\033",output)
            self.assertIn("EVERYDAY",output)
            self.assertIn("REMOTE ACCESS",output)
            plain = " ".join(output.split())
            self.assertIn("ttyx [name] [-r] Open or resume a session. Add -r for remote access", plain)
            self.assertIn("ttyx -r Show session links and user links", plain)
            self.assertIn("ttyx work -r Enable remote access for work", plain)
            self.assertNotIn("--map", plain)
            self.assertNotRegex(output, r"[一-鿿]")
            everyday,billing = output.split("PLAN & BILLING")
            billing,toolkit = billing.split("04  TOOLKIT")
            self.assertIn("ttyx terminals [-i]", toolkit)
            self.assertIn("ttyx token ", toolkit)
            self.assertNotIn("ttyx token", everyday)
            self.assertNotIn("ttyx terminals", everyday)
            self.assertNotIn("ttyx tokens", output)
            for name in ("plan","upgrade","billing"):
                self.assertNotIn("ttyx "+name,everyday)
                self.assertEqual(billing.count("ttyx "+name),1)
            self.assertLessEqual(max(map(len,output.splitlines())),80)
            if arg == "-hh":
                self.assertIn("~/.ttyx/config",output)

    def test_migration_and_repeated_install(self):
        # Use the actual installer with a private prefix and local stand-ins for downloads.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            old, new = home/".cc-term", home/".ttyx"
            prefix = home/"brew"
            tools = prefix/"bin"
            tools.mkdir(parents=True)
            for prog in ("tmux","ttyd","bat","btop","duf","tig","lazygit","qrencode","brew","vim"):
                (tools/prog).touch(mode=0o755)
            (tools/"python3").symlink_to(sys.executable)
            for d in ("bin","config","state","run","venv/bin","tmux/plugins/tpm/bin"):
                (old/d).mkdir(parents=True)
            (old/"bin/ttyx").touch(mode=0o755)
            (old/"bin/imgcat").touch(mode=0o755)
            (old/"venv/bin/python").symlink_to(sys.executable)
            (home/".profile").write_text("export KEEP_THIS=1")
            (home/".zshrc").write_text("# original zsh config\n")
            (old/"config/vimrc").write_text("set number\n")
            (old/"run/agg_credentials.json").write_text('{"fixture": true}')
            (old/"state/snapshot.json").write_text("saved state")
            (tools/"ttyx").symlink_to(old/"bin/ttyx")
            script=(self.root/"install.sh").read_text()
            script=script.replace('SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"','SCRIPT_DIR="$TEST_ROOT"')
            script=script.replace('BREW_PREFIX="$(brew_run --prefix)"','BREW_PREFIX="$HOME/brew"')
            script=script.replace('[[ "$(uname -s)" == Darwin ]]','true')
            env=dict(os.environ,HOME=tmp,ZDOTDIR=tmp,TEST_ROOT=str(self.root),PATH=str(tools)+":"+os.environ["PATH"],NO_COLOR="1")
            subprocess.check_output(["/bin/bash","-c",script,"setup","--no-completion"],env=env,text=True,stderr=subprocess.STDOUT)
            self.assertFalse((home/".bashrc").exists())
            self.assertEqual((home/".profile").read_text(),"export KEEP_THIS=1")
            self.assertEqual((home/".zshrc").read_text(),"# original zsh config\n")
            for _ in range(2):
                output=subprocess.check_output(["/bin/bash","-c",script],env=env,text=True,stderr=subprocess.STDOUT)
                self.assertIn("TTYX READY",output)
                self.assertEqual((new/"LICENSE").read_bytes(), (self.root/"LICENSE").read_bytes())
                self.assertFalse((home/".bash_profile").exists())
                self.assertTrue((home/".profile").read_text().startswith("export KEEP_THIS=1\n"))
                self.assertTrue((new/"config/completion.sh").is_file())
                self.assertTrue((new/"bin/ttyx_ui.py").is_file())
                for startup in [".bashrc", ".profile", ".zshrc"]:
                    self.assertEqual((home/startup).read_text().count("# ttyx tab completion"),1)
                self.assertIn("05/05",output)
                self.assertNotIn("already installed",output)
                self.assertNotIn("\033",output)
                self.assertTrue(old.is_symlink())
                self.assertEqual(old.resolve(),new.resolve())
                self.assertEqual(os.readlink(tools/"ttyx"),str(new/"bin/ttyx"))
                self.assertEqual((new/"config/vimrc").read_text(),"set number\n")
                self.assertTrue((new/"config/vimrc.dist").exists())
                self.assertEqual((new/"run/agg_credentials.json").read_text(),'{"fixture": true}')
                self.assertEqual((new/"state/snapshot.json").read_text(),"saved state")
            old.unlink()
            old.mkdir()
            result=subprocess.run(["/bin/bash","-c",script],env=env,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn("No files were merged",result.stderr)
