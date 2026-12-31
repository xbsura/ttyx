"""Refresh public links without recreating local sessions or relay identities."""
import http.client
import json
import os
import re
import select
import sys
import tempfile
import termios
import tty

import ttyx_plan as client
from ttyx_ui import Console


def choose(names):
    if not names:
        raise RuntimeError("No remote sessions. Enable access with ttyx NAME -r first.")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("Use ttyx -f NAME or run ttyx -f in an interactive terminal.")
    ui = Console()
    p = ui.paint
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    selected = set()
    current = 0
    try:
        tty.setcbreak(fd)
        print("\033[?1049h\033[?25l", end="")
        while True:
            cols, lines = os.get_terminal_size(fd)
            page = max(1, lines - 9)
            start = min(max(0,current - page // 2),max(0,len(names) - page))
            print("\033[H\033[2J",end="")
            ui.header("Refresh session links", f"{len(selected)} selected")
            for i in range(start, min(len(names),start+page)):
                mark = "[x]" if i in selected else "[ ]"
                item = p(mark, "mint" if i in selected else "muted") + "  " + names[i][:max(1,cols-12)]
                print(("  " + p("› ", "pink") if i == current else "    ") + item)
            print()
            print(p("  ↑/↓ Move   Space Select   A All   Enter Refresh   Esc Cancel", "violet"))
            print(p("  Old links will stop working.", "muted"),flush=True)
            key = os.read(fd,1)
            if key == b"\x1b":
                if not select.select([fd],[],[],0.12)[0]:
                    return []
                if os.read(fd,1) in (b"[",b"O"):
                    key = {b"A":b"k",b"B":b"j"}.get(os.read(fd,1),b"?")
            if key in (b"",b"q",b"\x03",b"\x04"):
                return []
            if key in (b"\n",b"\r"):
                if selected:
                    return [names[i] for i in sorted(selected)]
            elif key == b"k":
                current = (current - 1) % len(names)
            elif key == b"j":
                current = (current + 1) % len(names)
            elif key == b" ":
                selected.symmetric_difference_update({current})
            elif key.lower() == b"a":
                selected = set() if len(selected)==len(names) else set(range(len(names)))
    finally:
        termios.tcsetattr(fd,termios.TCSADRAIN,saved)
        print("\033[?25h\033[?1049l",end="",flush=True)


def remember(pair, sessions, user_key):
    """Do not replace the installation identity used by billing and reconnects."""
    for path in client.RUN.glob("ttyd-*.json"):
        try:
            item = json.loads(path.read_text())
        except (ValueError, FileNotFoundError):
            continue
        if item.get("agg_key") != pair["agg_key"]:
            continue
        row = sessions.get(item.get("session_name"))
        item["user_key"] = user_key
        if row:
            item.update(proxy_path=row["path"], protected=row["protected"])
        with tempfile.NamedTemporaryFile(mode="w",dir=client.RUN,delete=False) as f:
            json.dump(item, f, indent=2, sort_keys=True)
        os.replace(f.name,path)


def main(args):
    user = args in (["user"], ["[user]"])
    if args[:1] == ["--"]:
        args = args[1:]
    if not user and any(not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*",n) for n in args):
        raise RuntimeError("Usage: ttyx -f [NAME ...] or ttyx -f user")
    host = os.getenv("CC_PROXY_HOST") or "ttyd.ink"
    port = int(os.getenv("CC_PROXY_PORT") or 443)
    if port != 443 and host not in ("127.0.0.1","localhost"):
        raise RuntimeError("Link refresh requires HTTPS.")
    origin = "https://" + host if port == 443 else f"http://{host}:{port}"
    pair = client.credentials(create=user)
    if not pair:
        raise RuntimeError("No remote sessions. Enable access with ttyx NAME -r first.")
    if not args:
        rows = client.relay("/api/links",dict(pair, action="list"))["sessions"]
        args = choose([row["name"] for row in rows if re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", row["name"])])
        if not args:
            print("No links changed.")
            return
    selected = [] if user else list(dict.fromkeys(args))
    with client.locked("refresh"):
        result = client.relay("/api/links",dict(pair,action="user" if user else "refresh",names=selected))
        sessions = {row["name"]:row for row in result["sessions"]}
        directory = result["user_key"]
        ui = Console()
        ui.header("User link refreshed" if user else "Session links refreshed")
        for name in selected:
            print("  " + ui.paint(name,"mint",bold=True) + "  " + origin + sessions[name]["path"])
        print("  " + ui.paint("User","violet",bold=True) + "  " + origin + "/" + directory + "\n",flush=True)
        remember(pair,sessions,directory)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        print("Cancelled.",file=sys.stderr)
        sys.exit(130)
    except (RuntimeError, ValueError, KeyError, OSError, http.client.HTTPException) as exc:
        print("[ttyx]", str(exc) if isinstance(exc,RuntimeError) else "Could not refresh links. Check your relay and retry.",file=sys.stderr)
        sys.exit(1)
