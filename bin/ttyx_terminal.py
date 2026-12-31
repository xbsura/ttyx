"""Select a macOS terminal and attach it to an existing ttyx session."""
import argparse
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from ttyx_ui import Console

# Display name, macOS bundle name, stand-alone command, initial command flags.
TERMINALS = {
    "iterm2": ("iTerm2", "iTerm", None, ()),
    "terminal": ("Terminal.app", "Terminal", None, ()),
    "ghostty": ("Ghostty", "Ghostty", "ghostty", ("-e",)),
    "wezterm": ("WezTerm", "WezTerm", "wezterm", ("start", "--always-new-process", "--")),
    "kitty": ("kitty", "kitty", "kitty", ()),
    "alacritty": ("Alacritty", "Alacritty", "alacritty", ("-e",)),
}
ALIASES = {"iterm":"iterm2", "iterm.app":"iterm2", "apple_terminal":"terminal",
           "terminal.app":"terminal", "apple":"terminal"}

ITERM = """
on run argv
    set attachCmd to item 1 of argv
    tell application id "com.googlecode.iterm2"
        if (count of windows) is 0 then
            create window with default profile command attachCmd
        else
            tell current window to create tab with default profile command attachCmd
        end if
        activate
    end tell
end run
"""


def command_file(attach):
    """Ask macOS Terminal to open a user-only, single-use command document."""
    with tempfile.NamedTemporaryFile("w", prefix="ttyx-", suffix=".command", delete=False) as script:
        script.write('#!/bin/sh\n/bin/rm -f -- "$0"\nexec ' + shlex.join(attach) + '\n')
        os.fchmod(script.fileno(), 0o700)
    return script.name


def find_app(key):
    _, name, command, _ = TERMINALS[key]
    for base in (Path("/Applications"), Path.home() / "Applications", Path("/System/Applications/Utilities")):
        app = base / (name + ".app")
        if app.is_dir():
            return str(app)
    return shutil.which(command) if command else None


def normalize(value):
    value = value.strip().lower()
    return ALIASES.get(value, value)


def select():
    name = normalize(os.getenv("TTYX_TERMINAL", "auto"))
    if name != "auto":
        if name not in TERMINALS:
            raise ValueError("Unknown terminal. See ttyx terminals for valid names.")
        if not find_app(name):
            raise ValueError(f"{TERMINALS[name][0]} is not installed. Try ttyx --terminal terminal.")
        return name
    current = normalize(os.getenv("TERM_PROGRAM", ""))
    candidates = [current]
    for marker, key in (("KITTY_WINDOW_ID","kitty"), ("ALACRITTY_WINDOW_ID","alacritty"),
                        ("WEZTERM_PANE","wezterm"), ("GHOSTTY_RESOURCES_DIR","ghostty")):
        if os.getenv(marker):
            candidates.append(key)
    for key in candidates + ["iterm2", "terminal"]:
        if key in TERMINALS and find_app(key):
            return key
    raise ValueError("No supported terminal detected. See ttyx terminals.")


def launch_args(key, session):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", session):
        raise ValueError("Invalid session name.")
    path = find_app(key)
    tmux = shutil.which("tmux")
    if not path or not tmux:
        raise ValueError("The selected terminal and tmux must both be installed.")
    attach = [tmux, "-L", "cc-term", "attach-session", "-t", "=" + session]
    if os.getenv("TMUX_TMPDIR"):
        attach = ["/usr/bin/env", "TMUX_TMPDIR="+os.environ["TMUX_TMPDIR"], *attach]
    if key == "iterm2":
        return ["osascript", "-e", ITERM, shlex.join(attach)]
    if key == "terminal":
        return ["/usr/bin/open", "-a", path, command_file(attach)]
    command = [*TERMINALS[key][3], *attach]
    if path.endswith(".app"):
        return ["/usr/bin/open", "-n", "-a", path, "--args", *command]
    return [path, *command]


def install_missing(keys, ui):
    """Only third-party apps have Homebrew casks. Never reinstall a detected app."""
    if not keys:
        return
    brew = shutil.which("brew") or shutil.which("brew", path="/opt/homebrew/bin:/usr/local/bin")
    if not brew:
        raise ValueError("Homebrew is required to install terminals. Run the ttyx installer first.")
    env = dict(os.environ, HOMEBREW_NO_ASK="1")
    env.pop("HOMEBREW_ASK", None)
    for i, key in enumerate(keys, 1):
        label = TERMINALS[key][0]
        print("  " + ui.paint(f"{i:02}/{len(keys):02}", "violet") + f"  Installing {label}…", flush=True)
        try:
            result = subprocess.run([brew, "install", "--cask", key], env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, errors="replace")
        except OSError as exc:
            raise ValueError(f"Could not run Homebrew: {exc}") from exc
        if result.returncode:
            print("\n".join(result.stdout.splitlines()[-6:]), file=sys.stderr)


def list_terminals(args):
    parser = argparse.ArgumentParser(prog="ttyx terminals", description="Detect supported terminal apps.")
    parser.add_argument("-i", action="store_true", help="Install all missing third-party apps with Homebrew")
    options = parser.parse_args(args)
    ui = Console()
    p = ui.paint
    installed = {key for key in TERMINALS if find_app(key)}
    missing = [key for key in TERMINALS if key != "terminal" and key not in installed]
    if options.i and missing:
        ui.header("Install terminals", "Homebrew")
        install_missing(missing, ui)
        installed.update(key for key in missing if find_app(key))
    try:
        selected = select()
    except ValueError:
        selected = None
    ui.header("Terminal apps", f"{len(installed)} of {len(TERMINALS)} installed")
    for key, (label, *_) in TERMINALS.items():
        if key == selected:
            status, tone = "selected", "mint"
        elif key in installed:
            status, tone = "installed", "blue"
        elif key == "terminal":
            status, tone = "unavailable", "muted"
        else:
            status, tone = "not installed", "muted"
        print("  " + p(f"{label:13}", bold=True) + "  " + p(f"{key:10}", "violet") + "  " + p(status, tone))
    print()
    if options.i:
        failed = [key for key in missing if key not in installed]
        if failed:
            raise ValueError("Still missing: " + ", ".join(failed) + ". Check Homebrew and retry.")
    elif missing:
        print("  " + p("ttyx terminals -i", "mint") + f"  Install missing apps ({len(missing)})\n")


def main(action, *args):
    if action == "list":
        return list_terminals(args)
    selected = select()
    if action == "open":
        cmd = launch_args(selected, args[0])
        env = {k:v for k,v in os.environ.items() if k not in ("TMUX","TMUX_PANE")}
        if selected == "iterm2":
            subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL, check=True, timeout=60)
        elif cmd[0] == "/usr/bin/open":
            try:
                subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL, check=True, timeout=15)
            except (OSError, subprocess.SubprocessError):
                if selected == "terminal":
                    Path(cmd[-1]).unlink(missing_ok=True)
                raise
        else:
            subprocess.Popen(cmd, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif action != "check":
        raise ValueError("Expected list, check or open.")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print("[ttyx]", str(exc) if isinstance(exc,ValueError) else
              "Terminal launch failed. Check the app installation or choose another terminal.",
              file=sys.stderr)
        sys.exit(1)
