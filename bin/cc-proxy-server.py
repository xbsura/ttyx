#!/usr/bin/env python3
"""
ttyx proxy server

Serves an aggregate session page and routes requests to registered backends.
Supports four registration kinds:
- backend: local HTTP/WebSocket backends routed by ?token=
- tmate: metadata-only entries rendered on the aggregate page and exposed as
  local redirect URLs under /tmate/<token>
- ttyd: local ttyd backends addressed by a public viewer link
- tunnel: remote ttyd backends connected via WebSocket reverse tunnel
"""

import argparse
import asyncio
import base64
import hashlib
import http.client
import json
import os
import secrets
import signal
import sqlite3
import struct
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ttyx_billing import Billing, BillingError, FREE, OFFER
from ttyx_auth import Accounts
from ttyx_metrics import Metrics
from ttyx_access import Access, GRANT_TTL, source_ip

WS_MAGIC = b"258EAFA5-E914-47DA-95CA-5AB9141CE108"
TMUX_SOCKET = "cc-term"

backends = {}
tmate_sessions = {}
ttyd_sessions = {}  # Internal transport token -> active route and optional gate verifier
agg_keys = {}  # agg_key -> agg_secret
tunnel_controls = {}  # token -> {"reader": r, "writer": w, "keepalive": task}
pending_conns = {}  # conn_id -> asyncio.Future resolving to (reader, writer)


def ws_accept_key(key):
    h = hashlib.sha1((key + WS_MAGIC.decode()).encode()).digest()
    return base64.b64encode(h).decode()


def ws_encode_frame(data, opcode=0x01, masked=False):
    if isinstance(data, str):
        data = data.encode("utf-8")
    length = len(data)
    frame = bytearray()
    frame.append(0x80 | opcode)
    mask_bit = 0x80 if masked else 0x00
    if length < 126:
        frame.append(mask_bit | length)
    elif length < 65536:
        frame.append(mask_bit | 126)
        frame.extend(struct.pack(">H", length))
    else:
        frame.append(mask_bit | 127)
        frame.extend(struct.pack(">Q", length))
    if masked:
        mask_key = os.urandom(4)
        frame.extend(mask_key)
        masked_data = bytearray(data)
        for index in range(len(masked_data)):
            masked_data[index] ^= mask_key[index % 4]
        frame.extend(masked_data)
    else:
        frame.extend(data)
    return bytes(frame)


async def ws_read_frame(reader):
    head = await reader.readexactly(2)
    opcode = head[0] & 0x0F
    masked = (head[1] >> 7) & 1
    length = head[1] & 0x7F
    if length == 126:
        raw = await reader.readexactly(2)
        length = struct.unpack(">H", raw)[0]
    elif length == 127:
        raw = await reader.readexactly(8)
        length = struct.unpack(">Q", raw)[0]
    mask_key = await reader.readexactly(4) if masked else None
    payload = await reader.readexactly(length)
    if mask_key:
        payload = bytearray(payload)
        for index in range(len(payload)):
            payload[index] ^= mask_key[index % 4]
        payload = bytes(payload)
    return opcode, payload


def parse_http_request(data):
    lines = data.decode("utf-8", errors="replace").split("\r\n")
    first_line = lines[0].split(" ")
    method = first_line[0]
    path = first_line[1] if len(first_line) > 1 else "/"
    headers = {}
    for line in lines[1:]:
        if ": " in line:
            key, val = line.split(": ", 1)
            headers[key.lower()] = val
    return method, path, headers


def run_tmux_cmd(*args, timeout=5):
    try:
        return subprocess.run(
            ["tmux", "-L", TMUX_SOCKET, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def list_tmux_windows(session_name):
    if not session_name:
        return []
    result = run_tmux_cmd(
        "list-windows", "-t", session_name, "-F",
        "#{window_index}\t#{window_name}\t#{window_active}\t#{window_zoomed_flag}",
    )
    if result.returncode != 0:
        return []

    items = []
    for line in result.stdout.strip().split("\n"):
        if not line:
            continue
        parts = line.split("\t")
        items.append({
            "index": parts[0] if len(parts) > 0 else "0",
            "name": parts[1] if len(parts) > 1 else "window",
            "active": parts[2] if len(parts) > 2 else "0",
            "zoomed": parts[3] if len(parts) > 3 else "0",
        })
    return items


def list_tmux_panes(session_name):
    if not session_name:
        return []
    result = run_tmux_cmd(
        "list-panes", "-t", session_name, "-F",
        "#{window_index}\t#{window_name}\t#{pane_index}\t#{pane_title}\t#{pane_active}\t#{pane_current_command}\t#{window_zoomed_flag}",
    )
    if result.returncode != 0:
        return []

    items = []
    for line in result.stdout.strip().split("\n"):
        if not line:
            continue
        parts = line.split("\t")
        items.append({
            "window_index": parts[0] if len(parts) > 0 else "0",
            "window_name": parts[1] if len(parts) > 1 else "window",
            "pane_index": parts[2] if len(parts) > 2 else "0",
            "pane_title": parts[3] if len(parts) > 3 else "",
            "pane_active": parts[4] if len(parts) > 4 else "0",
            "pane_command": parts[5] if len(parts) > 5 else "",
            "window_zoomed": parts[6] if len(parts) > 6 else "0",
        })
    return items


def select_tmux_target(session_name, window_index, pane_index=None, zoom=False):
    if not session_name or window_index in (None, ""):
        return {"ok": False, "error": "Missing session or window target"}

    window_target = f"{session_name}:{window_index}"
    select_window = run_tmux_cmd("select-window", "-t", window_target)
    if select_window.returncode != 0:
        return {
            "ok": False,
            "error": (select_window.stderr or select_window.stdout or "select-window failed").strip(),
        }

    if pane_index in (None, ""):
        return {"ok": True, "session": session_name, "window": str(window_index), "pane": ""}

    pane_target = f"{window_target}.{pane_index}"
    select_pane = run_tmux_cmd("select-pane", "-t", pane_target)
    if select_pane.returncode != 0:
        return {
            "ok": False,
            "error": (select_pane.stderr or select_pane.stdout or "select-pane failed").strip(),
        }

    if zoom:
        zoom_state = run_tmux_cmd("display-message", "-p", "-t", window_target, "#{window_zoomed_flag}")
        if zoom_state.returncode == 0 and zoom_state.stdout.strip() == "1":
            run_tmux_cmd("resize-pane", "-Z", "-t", pane_target)
        zoom_result = run_tmux_cmd("resize-pane", "-Z", "-t", pane_target)
        if zoom_result.returncode != 0:
            return {
                "ok": False,
                "error": (zoom_result.stderr or zoom_result.stdout or "resize-pane failed").strip(),
            }

    return {
        "ok": True,
        "session": session_name,
        "window": str(window_index),
        "pane": str(pane_index),
        "zoom": bool(zoom),
    }


def normalize_tmux_session(session_name):
    if not session_name:
        return {"ok": False, "error": "Missing session"}
    panes = list_tmux_panes(session_name)
    seen_windows = set()
    for pane in panes:
        if pane.get("window_zoomed") != "1":
            continue
        window_index = pane.get("window_index", "")
        if not window_index or window_index in seen_windows:
            continue
        pane_index = pane.get("pane_index", "0")
        target = f"{session_name}:{window_index}.{pane_index}"
        result = run_tmux_cmd("resize-pane", "-Z", "-t", target)
        if result.returncode != 0:
            return {"ok": False, "error": (result.stderr or result.stdout or "normalize session failed").strip()}
        seen_windows.add(window_index)
    return {"ok": True, "session": session_name}


class ProxyServer:
    def __init__(self, port, token, html_path, data_dir=".", homepage_dir=None):
        self.port = port
        self.token = token
        self.data_dir = data_dir
        self.html_content = self._load_html(html_path)
        self.installer = ""
        self.homepage_html = ""
        self.docs_html = ""
        if homepage_dir:
            installer = os.path.join(homepage_dir, "install.sh")
            if os.path.isfile(installer):
                self.installer = self._load_html(installer)
            self.homepage_html = self._load_html(os.path.join(homepage_dir, "index.html"))
            self.docs_html = self._load_html(os.path.join(homepage_dir, "docs.html"))
        self._load_agg_keys()
        self.access = Access(data_dir)
        self.gate_html = self._load_html(os.path.join(os.path.dirname(os.path.abspath(__file__)), "../config/ttyd/gate.html"))
        self.viewer_html = self._load_html(os.path.join(os.path.dirname(os.path.abspath(__file__)), "../config/ttyd/viewer.html"))
        self.billing = Billing(data_dir)
        self.hosted = os.getenv("TTYX_HOSTED") == "1"
        self.metrics = Metrics(self.access) if self.hosted else None
        self.accounts = Accounts(self.billing) if self.hosted or self.billing.enabled else None
        self.login_html = self._load_html(os.path.join(homepage_dir, "login.html")) if homepage_dir else ""

    def _load_html(self, path):
        try:
            with open(path, "r") as handle:
                return handle.read()
        except FileNotFoundError:
            return "<html><body><h1>ttyx: index not found</h1></body></html>"

    def _generate_install_script(self):
        return """#!/bin/bash
# ttyx installer — https://github.com/xbsura/ttyx
set -e

REPO="https://github.com/xbsura/ttyx.git"
INSTALL_DIR="$HOME/.ttyx/src"

echo ""
echo "  ttyx installer"
echo "  =================="
echo ""

# Check macOS
if [[ "$(uname)" != "Darwin" ]]; then
    echo "Error: ttyx requires macOS."
    exit 1
fi

# Clone or update
if [[ -d "$INSTALL_DIR" ]]; then
    echo "[ttyx] Updating existing installation..."
    cd "$INSTALL_DIR"
    git pull --ff-only origin main 2>/dev/null || git pull origin main
else
    echo "[ttyx] Cloning ttyx..."
    git clone "$REPO" "$INSTALL_DIR"
    cd "$INSTALL_DIR"
fi

echo "[ttyx] Running install.sh..."
echo ""
./install.sh

echo ""
echo "[ttyx] Installation complete!"
echo "[ttyx] Open a new terminal window and run: ttyx"
echo ""
"""

    def _load_agg_keys(self):
        global agg_keys
        path = os.path.join(self.data_dir, "agg_keys.json")
        try:
            with open(path, "r") as f:
                agg_keys = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            agg_keys = {}

    def _save_agg_keys(self):
        path = os.path.join(self.data_dir, "agg_keys.json")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path + ".tmp", "w") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(agg_keys, f, indent=2)
        os.replace(path + ".tmp", path)

    def http_response(self, status, content_type, body, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        header = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n"
        )
        if extra_headers:
            for key, value in extra_headers.items():
                header += f"{key}: {value}\r\n"
        header += "\r\n"
        return header.encode() + body

    def _parse_path_and_query(self, raw_path):
        parsed = urlparse(raw_path)
        query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
        return parsed.path, query

    def _registration_allowed(self, query):
        if not self.token:
            return True
        return query.get("token", "") == self.token

    def _tmate_payloads(self, filter_agg_key=""):
        items = []
        for token, info in tmate_sessions.items():
            if filter_agg_key and info.get("agg_key") != filter_agg_key:
                continue
            item = {k: v for k, v in info.items() if k not in ("password", "username")}
            item["token"] = token
            session_agg_key = info.get("agg_key", "")
            if session_agg_key:
                item["proxy_path"] = f"/{session_agg_key}/{token}"
            else:
                item["proxy_path"] = f"/tmate/{token}"
            items.append(item)
        for token, info in ttyd_sessions.items():
            if filter_agg_key and info.get("agg_key") != filter_agg_key:
                continue
            item = {k:info[k] for k in ("kind", "name", "label", "windows", "attached", "protected", "read_only", "created_at")}
            item["proxy_path"] = item["web_url"] = "/" + info["path"] + "/"
            items.append(item)
        items.sort(key=lambda item: item.get("name", item.get("label", "")))
        return items

    def _session_allowed(self, session_name):
        if not session_name:
            return False
        return (
            any(info.get("name") == session_name for info in tmate_sessions.values())
            or any(info.get("name") == session_name and not info.get("protected") and not info.get("read_only") for info in ttyd_sessions.values())
        )

    async def _reply(self, writer, status, body, content="text/plain; charset=utf-8", headers=None):
        writer.write(self.http_response(status, content, body, headers))
        try:
            await writer.drain()
        finally:
            writer.close()

    async def _missing(self, writer, ip, record=True):
        if record:
            self.access.allowed(ip, record=True)
        await self._reply(writer, "404 Not Found", "Not found")

    async def _links(self, writer, raw):
        """Owner-only operations. Viewer URLs never grant permission to rotate links."""
        try:
            data = json.loads(raw)
            owner = self._owner(data)
            rows = {i["name"]: i for i in ttyd_sessions.values() if i["agg_key"] == owner}
            action = data.get("action")
            if action == "stats":
                if self.metrics is None or type(data.get("enabled")) is not bool:
                    raise BillingError(400, "Hosted statistics unavailable.")
                self.metrics.preference(owner, data["enabled"])
            elif action == "user":
                self.access.refresh(owner, [], user=True)
            elif action == "refresh":
                names = data.get("names")
                if not isinstance(names, list) or not names or not all(isinstance(n,str) and n in rows for n in names):
                    raise BillingError(404, "Select an active remote session.")
                self.access.refresh(owner, [rows[n] for n in dict.fromkeys(names)])
            elif action != "list":
                raise BillingError(400, "Unknown link operation.")
            result = {"user_key":self.access.directory(owner),
                      "sessions":[{"name":n,"path":"/"+info["path"]+"/","protected":info["protected"],"read_only":info["read_only"]}
                                  for n,info in sorted(rows.items())]}
            status = "200 OK"
        except BillingError as exc:
            status, result = f"{exc.status} Link Error", {"error":str(exc)}
        except (KeyError, ValueError, TypeError, AttributeError):
            status, result = "400 Bad Request", {"error":"Invalid link request."}
        await self._reply(writer, status, json.dumps(result), "application/json")

    async def _gate(self, writer, method, suffix, headers, body, ip, info, secure):
        base = "/" + info["path"] + "/"
        if method == "POST" and suffix == "_ttyx/unlock":
            origin = headers.get("origin")
            if (headers.get("content-type","").split(";")[0].strip().lower() != "application/json"
                    or headers.get("sec-fetch-site","same-origin") != "same-origin"
                    or (origin and origin != ("https://" if secure else "http://") + headers.get("host",""))):
                await self._reply(writer, "403 Forbidden", "Access denied")
                return True
            try:
                fields = json.loads(body)
                user, password = fields.get("username"), fields.get("password")
            except (ValueError, AttributeError):
                user = password = None
            grant = await self.access.unlock(ip, info, user, password)
            if not grant:
                await self._reply(writer,"403 Forbidden","Access denied")
            else:
                cookie = f"ttyx_pass={grant}; Path={base}; Max-Age={GRANT_TTL}; HttpOnly; SameSite=Strict"
                if secure:
                    cookie += "; Secure"
                await self._reply(writer,"200 OK",'{"ok":true}',"application/json",{"Set-Cookie":cookie})
            return True
        if self.access.authorized(ip, info, headers):
            return False
        if method != "GET" or suffix or headers.get("upgrade"):
            await self._reply(writer,"403 Forbidden","Access denied")
            return True
        nonce = secrets.token_urlsafe(24)
        security = {
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'self'; base-uri 'none'; "
                f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; form-action 'none'",
            "X-Frame-Options":"SAMEORIGIN", "Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff",
        }
        await self._reply(writer,"200 OK",self.gate_html.replace("__NONCE__",nonce),
                          "text/html; charset=utf-8",security)
        return True

    async def _viewer(self, reader, writer, method, raw_path, headers, body, ip, secure):
        path = raw_path.partition("?")[0]
        parts = path[1:].split("/", 2)
        if len(parts) == 2 and not parts[1]:
            parts.pop()
        if len(parts) == 1:
            if method == "GET" and self.access.resolve(parts[0], agg_keys):
                return await self._reply(writer, "200 OK", self.html_content, "text/html; charset=utf-8",
                                         {"Referrer-Policy":"no-referrer"})
            return await self._missing(writer, ip)
        alias = "/".join(parts[:2])
        found = next(((token, row) for token,row in ttyd_sessions.items() if row["path"] == alias), None)
        if not found:
            return await self._missing(writer, ip)
        token, info = found
        if len(parts) == 2 and method == "GET":
            return await self._reply(writer, "302 Found", "", headers={"Location":"/"+alias+"/"})
        suffix = parts[2] if len(parts) == 3 else ""
        if suffix not in ("", "ws", "token", "_ttyx/unlock") or (suffix == "_ttyx/unlock" and not info["protected"]):
            return await self._missing(writer, ip)
        if info["protected"] and await self._gate(writer, method, suffix, headers, body, ip, info, secure):
            return
        # Both the mobile shell and its nested terminal pass through the same gate.
        mobile = any(tag in headers.get("user-agent","").lower() for tag in ("mobile", "android", "iphone", "ipad"))
        framed = raw_path.partition("?")[2] == "_ttyx_terminal=1"
        if not suffix and method == "GET" and not headers.get("upgrade") and not framed and (mobile or info["read_only"]):
            nonce = secrets.token_urlsafe(24)
            page = self.viewer_html.replace("__NONCE__", nonce).replace("__READ_ONLY__", json.dumps(info["read_only"]))
            policy = {"Content-Security-Policy":"default-src 'none'; frame-ancestors 'self'; frame-src 'self'; "
                      f"base-uri 'none'; form-action 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'",
                      "Referrer-Policy":"no-referrer", "X-Frame-Options":"SAMEORIGIN"}
            return await self._reply(writer, "200 OK", page, "text/html; charset=utf-8", policy)
        # ttyd retains its original base path across public URL rotations.
        backend_path = f"/{info['agg_key']}/{token}/" + suffix
        if "?" in raw_path and not framed:
            backend_path += "?" + raw_path.split("?", 1)[1]
        websocket = headers.get("upgrade","").lower() == "websocket"
        if websocket and headers.get("origin") and headers["origin"] != ("https://" if secure else "http://") + headers.get("host",""):
            return await self._reply(writer,"403 Forbidden","Access denied")
        viewers = self.access.viewers.setdefault(alias,set())
        viewers.add(writer)
        try:
            if info["kind"] == "tunnel":
                backend = await self._get_tunnel_backend(token)
                if not backend:
                    return await self._reply(writer,"504 Gateway Timeout","Tunnel unavailable")
                if writer.is_closing() or info["path"] != alias:
                    backend[1].close()
                    return
                if websocket:
                    await self._proxy_websocket_tunnel(reader, writer, backend_path, headers, *backend,
                                                       owner=info["agg_key"], mobile=mobile)
                else:
                    await self._proxy_http_tunnel(writer, method, backend_path, headers, body, *backend)
            elif websocket:
                await self._proxy_websocket(reader, writer, backend_path, headers, info["port"])
            else:
                await self._proxy_http(writer, backend_path, info["port"])
        finally:
            viewers.discard(writer)
            if not viewers:
                self.access.viewers.pop(alias,None)

    async def handle_client(self, reader, writer):
        log = lambda msg: print(f"[proxy] {msg}", file=sys.stderr, flush=True)
        try:
            # IMPORTANT: Do NOT wrap reader.read() in asyncio.wait_for() or
            # asyncio.timeout() — both break the StreamReader in Python 3.13
            # due to internal cancellation issues, making subsequent reads
            # return EOF. Use plain await instead.
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = await reader.read(8192)
                if not chunk:
                    writer.close()
                    return
                buf += chunk
                if len(buf) > 65536:
                    writer.close()
                    return
            hdr_end = buf.index(b"\r\n\r\n") + 4
            raw = buf[:hdr_end]
            extra = buf[hdr_end:]  # body data that arrived with headers
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            writer.close()
            return

        method, raw_path, headers = parse_http_request(raw)
        path, query = self._parse_path_and_query(raw_path)
        peername = writer.get_extra_info("peername", ("?", 0))
        trusted = os.getenv("TTYX_TRUST_PROXY") == "1" or (self.hosted and peername[0] in ("127.0.0.1", "::1"))
        ip = source_ip(peername[0],headers,trusted)
        secure = bool(writer.get_extra_info("ssl_object")) or (trusted and headers.get("x-forwarded-proto") == "https")
        public_link = not path.startswith("/api/") and path not in ("/","/login","/docs","/install","/favicon.ico","/robots.txt")
        if (public_link or path in ("/api/sessions","/api/windows","/api/panes","/api/select-pane","/api/normalize-session")
                or (path == "/" and "token" in query)) and not self.access.allowed(ip):
            return await self._missing(writer, ip, record=False)
        log(f"{method} {path if path in ('/', '/docs', '/install') else '[session]'}")
        if headers.get("upgrade", "").lower() == "websocket":
            log("  -> WebSocket upgrade detected")

        body_data = b""
        try:
            content_length = int(headers.get("content-length", "0"))
            if (content_length < 0 or (path == "/api/events" and content_length > 128) or (path.startswith("/api/billing/") and content_length > 1048576)
                    or ((path.startswith("/api/auth/") or path in ("/api/links","/api/register") or path.endswith("/_ttyx/unlock")) and content_length > 65536)):
                raise ValueError
        except ValueError:
            writer.write(self.http_response("400 Bad Request", "text/plain", "Invalid content length"))
            await writer.drain()
            writer.close()
            return
        if content_length > 0:
            body_data = extra[:content_length]
            remaining = content_length - len(body_data)
            if remaining > 0:
                try:
                    body_data += await reader.readexactly(remaining)
                except Exception:
                    pass

        if path == "/api/events" and method == "POST" and self.metrics:
            if (headers.get("dnt") != "1" and headers.get("sec-gpc") != "1"
                    and headers.get("sec-fetch-site", "same-origin") == "same-origin"
                    and headers.get("content-type", "").split(";")[0].strip() == "application/json"):
                try:
                    self.metrics.event(json.loads(body_data))
                except (ValueError, sqlite3.Error):
                    pass
            return await self._reply(writer, "204 No Content", "")

        if path == "/login" and method == "GET" and self.accounts and self.login_html:
            nonce = secrets.token_urlsafe(24)
            security = {
                "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff", "Cross-Origin-Opener-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
                    f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; form-action 'none'",
            }
            writer.write(self.http_response("200 OK", "text/html; charset=utf-8",
                                            self.login_html.replace("__NONCE__", nonce), security))
            await writer.drain()
            writer.close()
            return

        if path.startswith("/api/auth/") and method == "POST":
            await self._handle_auth(writer, path[len("/api/auth/"):], body_data, headers, ip)
            return

        if path == "/api/billing/availability" and method == "GET":
            mode = self.billing.mode if self.billing.enabled else "off"
            writer.write(self.http_response("200 OK", "application/json", json.dumps({"billing": mode})))
            await writer.drain()
            writer.close()
            return

        if path.startswith("/api/billing/") and method == "POST":
            await self._handle_billing(writer, path[len("/api/billing/"):], body_data, headers)
            return

        if path == "/api/agg/new" and method == "POST":
            if not self._registration_allowed(query):
                writer.write(self.http_response("403 Forbidden", "text/plain", "Invalid registration token"))
                await writer.drain()
                writer.close()
                return
            new_key = secrets.token_hex(6)
            new_secret = secrets.token_hex(16)
            agg_keys[new_key] = new_secret
            self._save_agg_keys()
            writer.write(self.http_response(
                "200 OK", "application/json",
                json.dumps({"agg_key": new_key, "agg_secret": new_secret}),
            ))
            await writer.drain()
            writer.close()
            return

        if path == "/api/links" and method == "POST":
            return await self._links(writer, body_data)

        if path == "/api/register" and method == "POST":
            if not self._registration_allowed(query):
                writer.write(self.http_response("403 Forbidden", "text/plain", "Invalid registration token"))
                await writer.drain()
                writer.close()
                return
            await self._handle_register(writer, body_data)
            return

        # Tunnel control channel: WebSocket from tunnel client
        if path == "/api/tunnel" and headers.get("upgrade", "").lower() == "websocket":
            tunnel_token = query.get("token", "")
            info = ttyd_sessions.get(tunnel_token)
            if info and info.get("kind") == "tunnel":
                await self._handle_tunnel_control(reader, writer, headers, tunnel_token)
            else:
                writer.write(self.http_response("404 Not Found", "text/plain", "No tunnel session for this token"))
                await writer.drain()
                writer.close()
            return

        # Tunnel data channel: per-connection raw pipe from tunnel client
        if path.startswith("/api/tunnel/data/") and headers.get("upgrade", "").lower() == "tunnel":
            conn_id = path.rsplit("/", 1)[-1]
            if conn_id in pending_conns:
                await self._handle_tunnel_data(reader, writer, conn_id)
            else:
                writer.write(self.http_response("404 Not Found", "text/plain", "No pending connection"))
                await writer.drain()
                writer.close()
            return

        if path == "/api/unregister" and method == "POST":
            if not self._registration_allowed(query):
                writer.write(self.http_response("403 Forbidden", "text/plain", "Invalid registration token"))
                await writer.drain()
                writer.close()
                return
            await self._handle_unregister(writer, body_data)
            return

        if path == "/api/backends" and method == "GET":
            result = {
                token: {"label": info["label"], "port": info["port"]}
                for token, info in backends.items()
            }
            writer.write(self.http_response("200 OK", "application/json", json.dumps(result)))
            await writer.drain()
            writer.close()
            return

        if path == "/api/sessions" and method == "GET":
            alias = query.get("agg_key","")
            owner = self.access.resolve(alias, agg_keys)
            if not owner and (alias or self.hosted or trusted or peername[0] not in ("127.0.0.1", "::1")):
                return await self._missing(writer, ip)
            return await self._reply(writer,"200 OK",json.dumps(self._tmate_payloads(owner or "")),"application/json")

        if path == "/api/windows" and method == "GET":
            session_name = query.get("session", "")
            if not self._session_allowed(session_name):
                writer.write(self.http_response("404 Not Found", "application/json", json.dumps([])))
            else:
                writer.write(self.http_response("200 OK", "application/json", json.dumps(list_tmux_windows(session_name))))
            await writer.drain()
            writer.close()
            return

        if path == "/api/panes" and method == "GET":
            session_name = query.get("session", "")
            if not self._session_allowed(session_name):
                writer.write(self.http_response("404 Not Found", "application/json", json.dumps([])))
            else:
                writer.write(self.http_response("200 OK", "application/json", json.dumps(list_tmux_panes(session_name))))
            await writer.drain()
            writer.close()
            return

        if path == "/api/select-pane" and method == "POST":
            try:
                payload = json.loads(body_data.decode("utf-8") or "{}")
                session_name = payload.get("session", "")
                if not self._session_allowed(session_name):
                    result = {"ok": False, "error": "Session not found"}
                    writer.write(self.http_response("404 Not Found", "application/json", json.dumps(result)))
                else:
                    result = select_tmux_target(
                        session_name,
                        payload.get("window", ""),
                        payload.get("pane", ""),
                        bool(payload.get("zoom", False)),
                    )
                    status = "200 OK" if result.get("ok") else "400 Bad Request"
                    writer.write(self.http_response(status, "application/json", json.dumps(result)))
            except Exception as exc:
                writer.write(self.http_response(
                    "400 Bad Request",
                    "application/json",
                    json.dumps({"ok": False, "error": str(exc)}),
                ))
            await writer.drain()
            writer.close()
            return

        if path == "/api/normalize-session" and method == "POST":
            try:
                payload = json.loads(body_data.decode("utf-8") or "{}")
                session_name = payload.get("session", "")
                if not self._session_allowed(session_name):
                    result = {"ok": False, "error": "Session not found"}
                    writer.write(self.http_response("404 Not Found", "application/json", json.dumps(result)))
                else:
                    result = normalize_tmux_session(session_name)
                    status = "200 OK" if result.get("ok") else "400 Bad Request"
                    writer.write(self.http_response(status, "application/json", json.dumps(result)))
            except Exception as exc:
                writer.write(self.http_response(
                    "400 Bad Request",
                    "application/json",
                    json.dumps({"ok": False, "error": str(exc)}),
                ))
            await writer.drain()
            writer.close()
            return

        if path == "/" and method == "GET" and "token" not in query:
            content = self.homepage_html or self.html_content
            writer.write(self.http_response("200 OK", "text/html; charset=utf-8", content))
            await writer.drain()
            writer.close()
            return

        if path == "/docs" and method == "GET" and self.docs_html:
            writer.write(self.http_response("200 OK", "text/html; charset=utf-8", self.docs_html))
            await writer.drain()
            writer.close()
            return

        if path == "/install" and method == "GET":
            install_script = self.installer or self._generate_install_script()
            writer.write(self.http_response("200 OK", "text/plain; charset=utf-8", install_script))
            await writer.drain()
            writer.close()
            return

        if public_link and not path.startswith("/tmate/") and (self.hosted or query.get("token") not in backends):
            return await self._viewer(reader, writer, method, raw_path, headers, body_data, ip, secure)

        if path.startswith("/tmate/") and method == "GET":
            token = path.split("/", 2)[2]
            info = tmate_sessions.get(token)
            if not info or not info.get("web_url"):
                return await self._missing(writer, ip)
            else:
                writer.write(self.http_response(
                    "302 Found",
                    "text/plain",
                    f"Redirecting to {info['web_url']}",
                    {"Location": info["web_url"]},
                ))
            await writer.drain()
            writer.close()
            return

        token = query.get("token", "")
        if not token or token not in backends:
            if path == "/" and "token" in query:
                return await self._missing(writer, ip)
            writer.write(self.http_response(
                "404 Not Found", "text/plain", "No backend registered for this token.\n"
            ))
            await writer.drain()
            writer.close()
            return

        backend_port = backends[token]["port"]
        backend_query = {key: value for key, value in query.items() if key != "token"}
        if backend_query:
            backend_path = path + "?" + "&".join(f"{key}={value}" for key, value in backend_query.items())
        else:
            backend_path = path

        if headers.get("upgrade", "").lower() == "websocket":
            await self._proxy_websocket(reader, writer, backend_path, headers, backend_port)
            return

        await self._proxy_http(writer, backend_path, backend_port)

    @staticmethod
    def _owner(data):
        key, secret = data.get("agg_key"), data.get("agg_secret")
        if not isinstance(key, str) or not isinstance(secret, str) or not secret or not secret.isascii():
            raise BillingError(403, "invalid agg_key/agg_secret")
        if not secrets.compare_digest(agg_keys.get(key, ""), secret):
            raise BillingError(403, "invalid agg_key/agg_secret")
        return key

    @staticmethod
    def _mapping_names(owner):
        # A pending connection reserves a slot briefly. Broken handshakes cannot
        # reserve a paid slot forever. Connected tunnels are removed on close.
        now = time.time()
        for token, info in list(ttyd_sessions.items()):
            if (info["kind"] == "tunnel" and token not in tunnel_controls
                    and now - info["created_at"] > 60):
                ttyd_sessions.pop(token, None)
        return {item["name"] for table in (tmate_sessions, ttyd_sessions)
                for item in table.values() if item["agg_key"] == owner}

    def _usage(self, owner):
        account, group = self.accounts.group(owner) if self.accounts else (owner, {owner})
        return account, sum(len(self._mapping_names(key)) for key in group)

    async def _handle_auth(self, writer, action, body, headers, ip):
        status = "200 OK"
        try:
            if not self.accounts:
                raise BillingError(503, "Account login is not configured on this relay.")
            if not headers.get("content-type", "").lower().startswith("application/json"):
                raise BillingError(400, "Expected JSON.")
            data = json.loads(body)
            owner = ""
            if action in ("start", "poll", "cancel", "devices", "logout", "revoke"):
                if "origin" in headers:
                    raise BillingError(403, "Run this action from ttyx.")
                owner = self._owner(data)
            elif headers.get("origin") != self.billing.origin:
                raise BillingError(403, "Invalid login origin.")
            result = await asyncio.to_thread(self.accounts.handle, action, data, owner, ip)
        except BillingError as exc:
            status, result = f"{exc.status} Login Error", {"error":str(exc)}
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            status, result = "400 Bad Request", {"error":"Invalid sign-in request. Please try again."}
        except Exception as exc:
            print("[auth]", type(exc).__name__, file=sys.stderr)
            status, result = "503 Service Unavailable", {"error":"Sign-in failed. Please retry."}
        writer.write(self.http_response(status, "application/json", json.dumps(result)))
        await writer.drain()
        writer.close()

    async def _handle_billing(self, writer, action, body, headers):
        status = "200 OK"
        try:
            if action == "webhook":
                result = await asyncio.to_thread(self.billing.execute, action, "",
                                                 body, headers.get("stripe-signature", ""))
            elif action in ("plan", "checkout", "portal"):
                data = json.loads(body)
                owner = self._owner(data)
                user = self.accounts.session(owner, data, required=action != "plan") if self.accounts else None
                if action == "plan":
                    if user:
                        result = self.billing.plan(user["uid"])
                        result.update(signed_in=True, display=user["display"], mapped=self._usage(owner)[1])
                    else:
                        result = {"plan":"Free", "limit":FREE, "signed_in":False,
                                  "mapped":len(self._mapping_names(owner))}
                elif not user:
                    raise BillingError(401, "Sign in with ttyx login first.")
                elif action == "checkout" and data.get("offer") != OFFER:
                    raise BillingError(409, "Pricing changed. Update ttyx at https://ttyd.ink/install before checkout.")
                else:
                    result = await asyncio.to_thread(self.billing.execute, action, user["uid"])
            else:
                raise BillingError(404, "Unknown billing action.")
        except BillingError as exc:
            status, result = f"{exc.status} Billing Error", {"error": str(exc)}
        except (AttributeError, KeyError, TypeError, ValueError):
            status, result = "400 Bad Request", {"error": "Invalid billing request."}
        except Exception as exc:
            print("[billing]", type(exc).__name__, file=sys.stderr)
            status, result = "503 Service Unavailable", {"error": "Billing temporarily unavailable."}
        writer.write(self.http_response(status, "application/json", json.dumps(result)))
        await writer.drain()
        writer.close()

    def _drop_mapping(self, token):
        tmate_sessions.pop(token, None)
        item = ttyd_sessions.pop(token, None)
        if item:
            self.access.disconnect(item["path"])
        ctrl = tunnel_controls.pop(token, None)
        if ctrl:
            ctrl["keepalive"].cancel()
            ctrl["writer"].close()

    def _register(self, data, gate=None):
        kind = data.get("kind", "backend")
        if self.hosted and kind != "tunnel":
            raise BillingError(400, "The hosted relay only accepts reverse tunnels.")
        if kind == "backend":
            token = secrets.token_urlsafe(16)
            backends[token] = {"port": int(data["port"]), "label": data.get("label", "")}
            return {"token": token}
        if kind not in ("tmate", "ttyd", "tunnel"):
            raise BillingError(400, "Invalid session type.")
        owner = self._owner(data)
        name = data.get("name") or data.get("label")
        if not isinstance(name, str) or not name.strip():
            raise BillingError(400, "Missing session name.")
        token = secrets.token_urlsafe(16) if kind == "tmate" else data.get("token") or secrets.token_hex(12)
        current = ttyd_sessions.get(token) or tmate_sessions.get(token)
        if current and (current["agg_key"] != owner or current["name"] != name):
            raise BillingError(409, "Registration conflict.")
        if kind == "tmate":
            if not data.get("web_url"):
                raise BillingError(400, "Missing web URL.")
            item = {k: data.get(k, "") for k in ("web_url", "web_url_readonly", "ssh_command", "ssh_command_readonly")}
        else:
            port = int(data["port"]) if kind == "ttyd" else 0
            if kind == "ttyd" and not 0 < port <= 65535:
                raise BillingError(400, "Invalid ttyd port.")
            username, password = data.get("username",""), data.get("password","")
            if gate is None and (username or password):
                gate = self.access.make_gate(username, password)
            item = dict(port=port, read_only=data.get("read_only") is True)

        # No awaits between counting and reserving. Same-name remaps replace
        # only the requesting owner's registration and never take another slot.
        names = self._mapping_names(owner)
        account, mapped = self._usage(owner)
        limit = self.billing.plan(account)["limit"]
        if name not in names and mapped >= limit:
            raise BillingError(429, f"Remote access limit reached ({limit} sessions). Run ttyx plan to check usage.")
        if kind != "tmate":
            if not isinstance(token,str) or not token or not all(c.isascii() and (c.isalnum() or c in "_-") for c in token):
                raise BillingError(400, "Invalid session token.")
            path, gate = self.access.register(owner, name, token, gate, data.get("link_version") == 2,
                                              data.get("resume") is True)
            item.update(path=path, gate=gate, protected=bool(gate))
        for table in (ttyd_sessions, tmate_sessions):
            for old, info in list(table.items()):
                if info["agg_key"] == owner and info["name"] == name:
                    self._drop_mapping(old)
        item.update(kind=kind, name=name, agg_key=owner, created_at=int(time.time()),
                    label=data.get("label", name), windows=data.get("windows", "?"),
                    attached=data.get("attached", "0"))
        table = tmate_sessions if kind == "tmate" else ttyd_sessions
        table[token] = item
        if self.metrics and not data.get("resume"):
            self.metrics.record(owner, "registered")
        public = f"/{owner}/{token}" if kind == "tmate" else "/" + item["path"] + "/"
        return {"token":token, "path":public, "user_key":self.access.directory(owner),
                "protected":bool(item.get("protected")), "link_version":2}

    async def _handle_register(self, writer, body_data):
        status = "200 OK"
        try:
            data = json.loads(body_data)
            gate = None
            if data.get("username") or data.get("password"):
                self._owner(data)
                async with self.access.workers:
                    gate = await asyncio.to_thread(self.access.make_gate,data.pop("username",""),data.pop("password",""))
            result = self._register(data, gate)
        except BillingError as exc:
            status = {403:"403 Forbidden", 429:"429 Too Many Requests",
                      409:"409 Conflict"}.get(exc.status, "400 Bad Request")
            result = {"error":str(exc)}
        except (AttributeError, KeyError, ValueError, TypeError):
            status, result = "400 Bad Request", {"error":"Invalid registration."}
        writer.write(self.http_response(status, "application/json", json.dumps(result)))
        await writer.drain()
        writer.close()

    async def _handle_unregister(self, writer, body_data):
        try:
            data = json.loads(body_data.decode())
            token = data.get("token", "")
            removed = token in backends or token in tmate_sessions or token in ttyd_sessions
            backends.pop(token, None)
            self._drop_mapping(token)
            self.access.forget(token)
            if removed:
                writer.write(self.http_response("200 OK", "text/plain", "OK"))
            else:
                writer.write(self.http_response("404 Not Found", "text/plain", "Token not found"))
        except Exception as exc:
            writer.write(self.http_response("400 Bad Request", "text/plain", str(exc)))
        await writer.drain()
        writer.close()

    # ------------------------------------------------------------------
    # Tunnel support
    # ------------------------------------------------------------------

    async def _handle_tunnel_control(self, reader, writer, headers, token):
        """Handle the persistent WebSocket control channel from a tunnel client."""
        log = lambda msg: print(f"[tunnel-ctrl] {msg}", file=sys.stderr, flush=True)

        # Complete WebSocket handshake
        ws_key = headers.get("sec-websocket-key", "")
        accept = ws_accept_key(ws_key)
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n"
            "\r\n"
        )
        writer.write(resp.encode())
        await writer.drain()
        log("control channel connected")

        # Keepalive task
        async def keepalive():
            try:
                while True:
                    await asyncio.sleep(30)
                    writer.write(ws_encode_frame(
                        json.dumps({"action": "ping"}), opcode=0x01, masked=False
                    ))
                    await writer.drain()
            except (asyncio.CancelledError, Exception):
                pass

        ka_task = asyncio.ensure_future(keepalive())
        tunnel_controls[token] = {"reader": reader, "writer": writer, "keepalive": ka_task}

        try:
            while True:
                opcode, payload = await ws_read_frame(reader)
                if opcode == 0x08:  # close
                    log("tunnel client sent close")
                    break
                if opcode == 0x09:  # ping
                    writer.write(ws_encode_frame(payload, opcode=0x0A, masked=False))
                    await writer.drain()
                    continue
                if opcode == 0x0A:  # pong
                    continue
                # text/binary — expect JSON
                if opcode in (0x01, 0x02):
                    try:
                        msg = json.loads(payload)
                    except Exception:
                        continue
                    if msg.get("action") == "pong":
                        pass  # keepalive ack
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            log("tunnel client disconnected")
        finally:
            ka_task.cancel()
            if tunnel_controls.get(token, {}).get("writer") is writer:
                tunnel_controls.pop(token, None)
                item = ttyd_sessions.pop(token, None)
                if item:
                    self.access.disconnect(item["path"])
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_tunnel_data(self, reader, writer, conn_id):
        """Accept a data channel connection from the tunnel client."""
        log = lambda msg: print(f"[tunnel-data] {msg}", file=sys.stderr, flush=True)

        # Complete the Upgrade: tunnel handshake
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: tunnel\r\n"
            "Connection: Upgrade\r\n"
            "\r\n"
        )
        writer.write(resp.encode())
        await writer.drain()
        log(f"data channel ready for {conn_id[:8]}...")

        future = pending_conns.get(conn_id)
        if future and not future.done():
            future.set_result((reader, writer))
        else:
            log(f"no pending connection for {conn_id[:8]}...")
            writer.close()

    async def _get_tunnel_backend(self, token):
        """Signal the tunnel client to open a data channel, wait for it."""
        log = lambda msg: print(f"[tunnel] {msg}", file=sys.stderr, flush=True)

        ctrl = tunnel_controls.get(token)
        if not ctrl:
            log("no tunnel client")
            return None

        conn_id = secrets.token_hex(16)
        future = asyncio.get_event_loop().create_future()
        pending_conns[conn_id] = future

        try:
            msg = json.dumps({"action": "connect", "conn_id": conn_id})
            ctrl["writer"].write(ws_encode_frame(msg, opcode=0x01, masked=False))
            await ctrl["writer"].drain()
        except Exception as exc:
            log(f"failed to signal tunnel client: {exc}")
            pending_conns.pop(conn_id, None)
            return None

        try:
            result = await asyncio.wait_for(future, timeout=10)
            return result
        except asyncio.TimeoutError:
            log(f"tunnel data channel timeout for {conn_id[:8]}...")
            pending_conns.pop(conn_id, None)
            return None

    async def _proxy_websocket_tunnel(self, client_reader, client_writer,
                                       raw_path, client_headers,
                                       backend_reader, backend_writer, *, owner, mobile):
        """WebSocket proxy using a tunnel data channel as the backend."""
        log = lambda msg: print(f"[ws-tunnel] {msg}", file=sys.stderr, flush=True)

        # Reconstruct WebSocket upgrade and send through tunnel to ttyd
        ws_key = client_headers.get("sec-websocket-key", "")
        ws_version = client_headers.get("sec-websocket-version", "13")
        ws_protocol = client_headers.get("sec-websocket-protocol", "")
        ws_extensions = client_headers.get("sec-websocket-extensions", "")
        upgrade_req = (
            f"GET {raw_path} HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: {ws_version}\r\n"
        )
        if ws_protocol:
            upgrade_req += f"Sec-WebSocket-Protocol: {ws_protocol}\r\n"
        if ws_extensions:
            upgrade_req += f"Sec-WebSocket-Extensions: {ws_extensions}\r\n"
        upgrade_req += "\r\n"

        log("forwarding upgrade through tunnel")
        backend_writer.write(upgrade_req.encode())
        await backend_writer.drain()

        # Read backend 101 response
        resp_buf = b""
        try:
            while b"\r\n\r\n" not in resp_buf:
                chunk = await backend_reader.read(8192)
                if not chunk:
                    break
                resp_buf += chunk
        except Exception as exc:
            log(f"tunnel backend handshake FAILED: {exc}")
            client_writer.write(self.http_response("502 Bad Gateway", "text/plain", "Tunnel backend handshake failed"))
            await client_writer.drain()
            client_writer.close()
            backend_writer.close()
            return

        if resp_buf.partition(b"\r\n")[0].split()[1:2] != [b"101"]:
            log(f"tunnel backend rejected WS: {resp_buf[:200]!r}")
            client_writer.write(self.http_response("502 Bad Gateway", "text/plain", "Tunnel backend rejected WebSocket"))
            await client_writer.drain()
            client_writer.close()
            backend_writer.close()
            return

        resp_end = resp_buf.index(b"\r\n\r\n") + 4
        resp_headers = resp_buf[:resp_end]
        resp_extra = resp_buf[resp_end:]

        log("tunnel backend 101 OK, forwarding to client")
        client_writer.write(resp_headers)
        if resp_extra:
            client_writer.write(resp_extra)
        await client_writer.drain()

        # Only an accepted terminal socket counts, never a landing page or password prompt.
        if self.metrics and client_headers.get("dnt") != "1" and client_headers.get("sec-gpc") != "1":
            self.metrics.record(owner, "connected")
            if mobile:
                self.metrics.record(owner, "phone")

        # Raw byte relay
        async def pipe(tag, r, w):
            try:
                while True:
                    data = await r.read(65536)
                    if not data:
                        log(f"{tag}: EOF")
                        break
                    w.write(data)
                    await w.drain()
            except Exception as exc:
                log(f"{tag}: {type(exc).__name__}: {exc}")
            finally:
                try:
                    w.close()
                except Exception:
                    pass

        await asyncio.gather(
            pipe("c2t", client_reader, backend_writer),
            pipe("t2c", backend_reader, client_writer),
        )

    async def _proxy_http_tunnel(self, client_writer, method, raw_path, client_headers,
                                  body_data, backend_reader, backend_writer):
        """HTTP proxy using a tunnel data channel as the backend."""
        log = lambda msg: print(f"[http-tunnel] {msg}", file=sys.stderr, flush=True)

        # Reconstruct the HTTP request and send through tunnel
        req = f"{method} {raw_path} HTTP/1.1\r\nHost: localhost\r\n"
        for key in ("accept", "accept-encoding", "accept-language", "user-agent",
                     "cache-control"):
            val = client_headers.get(key)
            if val:
                req += f"{key}: {val}\r\n"
        if body_data:
            req += f"Content-Length: {len(body_data)}\r\n"
        req += "Connection: close\r\n\r\n"

        log(f"forwarding {method} through tunnel")
        backend_writer.write(req.encode())
        if body_data:
            backend_writer.write(body_data)
        await backend_writer.drain()

        # Read complete response from backend
        resp_buf = b""
        try:
            while True:
                chunk = await backend_reader.read(65536)
                if not chunk:
                    break
                resp_buf += chunk
        except Exception as exc:
            log(f"tunnel backend response error: {exc}")

        if resp_buf:
            client_writer.write(resp_buf)
        else:
            client_writer.write(self.http_response("502 Bad Gateway", "text/plain", "Tunnel backend error"))
        await client_writer.drain()
        client_writer.close()
        backend_writer.close()

    # ------------------------------------------------------------------

    async def _proxy_http(self, writer, raw_path, backend_port):
        loop = asyncio.get_event_loop()

        def _fetch():
            conn = http.client.HTTPConnection("localhost", backend_port, timeout=10)
            try:
                conn.request("GET", raw_path)
                resp = conn.getresponse()
                body = resp.read()
                content_type = resp.getheader("Content-Type", "text/plain")
                return resp.status, content_type, body
            finally:
                conn.close()

        try:
            status_code, content_type, body = await loop.run_in_executor(None, _fetch)
            status_map = {200: "200 OK", 302: "302 Found", 403: "403 Forbidden", 404: "404 Not Found"}
            status_text = status_map.get(status_code, str(status_code))
            writer.write(self.http_response(status_text, content_type, body))
        except Exception as exc:
            writer.write(self.http_response("502 Bad Gateway", "text/plain", f"Proxy error: {exc}"))
        await writer.drain()
        writer.close()

    async def _proxy_websocket(self, client_reader, client_writer, raw_path, client_headers, backend_port):
        """Transparent WebSocket proxy: forward exact handshake, raw byte relay."""
        log = lambda msg: print(f"[ws-proxy] {msg}", file=sys.stderr, flush=True)

        log(f"connecting to backend localhost:{backend_port}")
        try:
            remote_reader, remote_writer = await asyncio.wait_for(
                asyncio.open_connection("localhost", backend_port), timeout=10
            )
        except Exception as exc:
            log(f"backend connect FAILED: {exc}")
            client_writer.write(self.http_response("502 Bad Gateway", "text/plain", f"Backend error: {exc}"))
            await client_writer.drain()
            client_writer.close()
            return

        log("connected to backend")

        # Forward client's WebSocket upgrade to backend with proper header casing.
        # parse_http_request lowercases keys, so we reconstruct with correct casing
        # since libwebsockets (ttyd) may be case-sensitive.
        ws_key = client_headers.get("sec-websocket-key", "")
        ws_version = client_headers.get("sec-websocket-version", "13")
        ws_protocol = client_headers.get("sec-websocket-protocol", "")
        ws_extensions = client_headers.get("sec-websocket-extensions", "")
        upgrade_req = (
            f"GET {raw_path} HTTP/1.1\r\n"
            f"Host: localhost:{backend_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: {ws_version}\r\n"
        )
        if ws_protocol:
            upgrade_req += f"Sec-WebSocket-Protocol: {ws_protocol}\r\n"
        if ws_extensions:
            upgrade_req += f"Sec-WebSocket-Extensions: {ws_extensions}\r\n"
        upgrade_req += "\r\n"

        log(f"forwarding upgrade to backend")
        remote_writer.write(upgrade_req.encode())
        await remote_writer.drain()

        # Read backend 101 response — NO timeout wrappers on read() (Python 3.13)
        resp_buf = b""
        try:
            while b"\r\n\r\n" not in resp_buf:
                chunk = await remote_reader.read(8192)
                if not chunk:
                    break
                resp_buf += chunk
        except Exception as exc:
            log(f"backend handshake FAILED: {exc}")
            client_writer.write(self.http_response("502 Bad Gateway", "text/plain", "Backend handshake failed"))
            await client_writer.drain()
            client_writer.close()
            remote_writer.close()
            return

        if b"101" not in resp_buf:
            log(f"backend rejected WS: {resp_buf[:200]!r}")
            client_writer.write(self.http_response("502 Bad Gateway", "text/plain", "Backend rejected WebSocket"))
            await client_writer.drain()
            client_writer.close()
            remote_writer.close()
            return

        # Split headers from any trailing data (first WS frame may be bundled)
        resp_end = resp_buf.index(b"\r\n\r\n") + 4
        resp_headers = resp_buf[:resp_end]
        resp_extra = resp_buf[resp_end:]

        log("backend 101 OK, forwarding to client")

        # Forward exact backend 101 response to client
        client_writer.write(resp_headers)
        if resp_extra:
            client_writer.write(resp_extra)
        await client_writer.drain()

        # Raw byte relay
        async def pipe(tag, r, w):
            try:
                while True:
                    data = await r.read(65536)
                    if not data:
                        log(f"{tag}: EOF")
                        break
                    w.write(data)
                    await w.drain()
            except Exception as exc:
                log(f"{tag}: {type(exc).__name__}: {exc}")
            finally:
                try:
                    w.close()
                except Exception:
                    pass

        await asyncio.gather(
            pipe("c2r", client_reader, remote_writer),
            pipe("r2c", remote_reader, client_writer),
        )

    async def run(self):
        host = os.environ.get("CC_PROXY_BIND", "0.0.0.0")
        server = await asyncio.start_server(self.handle_client, host, self.port)
        async with server:
            await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description="ttyx proxy server")
    parser.add_argument("--port", type=int, default=9999)
    parser.add_argument("--token", type=str, default="", help="Optional token to protect registration API")
    parser.add_argument("--html", type=str, required=True, help="Aggregate index HTML path")
    parser.add_argument("--data-dir", type=str, default=".", help="Directory for relay credentials, link aliases, limits and billing state")
    parser.add_argument("--homepage-dir", type=str, default="", help="Directory containing homepage index.html and docs.html")
    args = parser.parse_args()

    server = ProxyServer(
        port=args.port, token=args.token, html_path=args.html,
        data_dir=args.data_dir, homepage_dir=args.homepage_dir or None,
    )
    signal.signal(signal.SIGTERM, lambda _s, _f: sys.exit(0))
    signal.signal(signal.SIGINT, lambda _s, _f: sys.exit(0))

    try:
        asyncio.run(server.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
