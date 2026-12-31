"""Exercise link rotation and access limits with a temporary relay and synthetic addresses."""
import asyncio
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
ADDRESS = "192.0.2.40"
OTHER = "192.0.2.41"


class AccessTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pair = dict(agg_key="testgroup", agg_secret="example")
        (self.root / "agg_keys.json").write_text(json.dumps({"testgroup": "example"}))
        env = patch.dict(os.environ, TTYX_HOSTED="", TTYX_TRUST_PROXY="1")
        env.start()
        self.addCleanup(env.stop)
        self.restart()

    def restart(self):
        self.module = runpy.run_path(str(ROOT / "bin/cc-proxy-server.py"))
        self.app = self.module["ProxyServer"](0, "", str(ROOT/"config/ttyd/index.html"), self.root)

    async def request(self, path, data=None, expected=200, ip=ADDRESS, headers=""):
        method = "GET" if data is None else "POST"
        body = b"" if data is None else json.dumps(data).encode()
        reader = asyncio.StreamReader()
        reader.feed_data((f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
                          f"X-Forwarded-For: {ip}\r\nX-Forwarded-Proto: https\r\n"
                          f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                          f"{headers}\r\n").encode() + body)
        reader.feed_eof()
        writer = Mock()
        writer.get_extra_info.side_effect = lambda k, *a: ("127.0.0.1", 0) if k == "peername" else None
        async def drain():
            pass
        writer.drain = drain
        with redirect_stderr(io.StringIO()):
            await self.app.handle_client(reader, writer)
        raw = writer.write.call_args.args[0]
        head, body = raw.split(b"\r\n\r\n", 1)
        self.assertEqual(int(head.split()[1]), expected, head.splitlines()[0])
        self.headers = head.decode()
        return body

    async def register(self, name="work", **kwargs):
        data = dict(self.pair, kind="tunnel", name=name, link_version=2, **kwargs)
        return json.loads(await self.request("/api/register", data))

    async def links(self, action, names=None, expected=200):
        data = dict(self.pair, action=action, names=names)
        return json.loads(await self.request("/api/links", data, expected))

    async def test_viewer_gate_and_analytics(self):
        self.app.metrics = self.module["Metrics"](self.app.access)
        import ttyx_metrics
        await self.request("/api/events", {"event":"visit", "source":"github"}, 204, headers="DNT: 1\r\n")
        self.assertEqual(ttyx_metrics.report(self.root)["public_events"], {})
        work = await self.register(read_only=True)
        self.assertIn(b"const readonly=true", await self.request(work["path"]))
        self.assertFalse(self.app._session_allowed("work"))
        self.assertTrue((await self.links("list"))["sessions"][0]["read_only"])
        await self.register("write")
        mobile = await self.request((await self.links("list"))["sessions"][1]["path"],headers="User-Agent: Mobile\r\n")
        self.assertIn(b"const readonly=false", mobile)
        self.assertEqual(ttyx_metrics.report(self.root)["connected_90d"], 0)
        await self.request("/api/links",dict(self.pair,action="stats",enabled=False))
        self.assertEqual(ttyx_metrics.report(self.root)["unique_installations"]["registered"],0)

    async def test_gate_and_independent_refresh(self):
        creds = dict(username="demo", password="示例口令")
        work = await self.register(**creds)
        other = await self.register("docs")
        old = work["path"]
        self.assertNotIn(work["token"], old)
        self.assertNotIn("testgroup", old)
        self.assertIn(b"Unlock terminal", await self.request(old))
        self.assertNotIn("WWW-Authenticate", self.headers)
        await self.request(old+"token", expected=403)
        await self.request(old+"ws", expected=403, headers="Upgrade: websocket\r\n")
        await self.request(old+"_ttyx/unlock", creds, 403, headers="Origin: https://other.example\r\n")
        await self.request(old+"_ttyx/unlock", creds)
        self.assertIn("HttpOnly; SameSite=Strict; Secure", self.headers)
        cookie = self.headers.split("Set-Cookie: ")[1].split(";")[0]
        row = self.module["ttyd_sessions"][work["token"]]
        self.assertTrue(self.app.access.authorized(ADDRESS, row, {"cookie":cookie}))
        self.assertFalse(self.app.access.authorized(OTHER, row, {"cookie":cookie}))
        directory = await self.request("/api/sessions?agg_key=testgroup")
        for private in ("salt", "digest", "bucket", "password", "username", work["token"]):
            self.assertNotIn(private.encode(), directory)
        self.assertNotIn(creds["password"].encode(), self.app.access.db.read_bytes())
        await self.request("/api/links", dict(self.pair, action="user", agg_secret="wrong"), 403)
        await self.links("refresh", ["work","missing"], 404)
        self.assertEqual(old, "/"+row["path"]+"/")
        viewer = Mock()
        self.app.access.viewers[row["path"]] = {viewer}
        result = await self.links("refresh", ["work"])
        viewer.close.assert_called_once()
        self.assertFalse(self.app.access.authorized(ADDRESS, row, {"cookie":cookie}))
        new = "/"+row["path"]+"/"
        self.assertNotEqual(new, old)
        self.assertEqual(result["user_key"], "testgroup")
        self.assertEqual(result["sessions"][0]["path"], other["path"])
        await self.request(old, expected=404)
        self.assertIn(b"Unlock terminal", await self.request(new))
        result = await self.links("user")
        alias = result["user_key"]
        self.assertEqual(result["sessions"][1]["path"], new)
        self.assertNotEqual(alias, "testgroup")
        await self.request("/testgroup", expected=404)
        await self.request("/api/sessions?agg_key=testgroup", expected=404)
        await self.request("/"+alias)
        self.restart()
        restored = await self.register(resume=True, token=work["token"])
        self.assertEqual((restored["path"], restored["user_key"], restored["protected"]), (new, alias, True))
        await self.request(new+"_ttyx/unlock", creds)

    async def test_password_budget_before_verification_across_rotation_and_restart(self):
        creds = dict(username="fixture", password="shared-example")
        first = await self.register(**creds)
        second = await self.register("second", username="other", password=creds["password"])
        different = await self.register("separate", username="fixture", password="different-example")
        now = 10**9
        with patch("ttyx_access.time.time", return_value=now) as clock:
            # The first valid submission also consumes a check. Reloads do not.
            await self.request(first["path"]+"_ttyx/unlock", creds)
            with patch("ttyx_access.password_digest", return_value="invalid") as digest:
                for i in range(9):
                    failure = await self.request(second["path"]+"_ttyx/unlock", dict(creds, username=str(i)), 403)
                self.assertEqual(digest.call_count, 9)
            await self.links("refresh", ["work"])
            self.restart()
            row = await self.register(resume=True, token=first["token"])
            check = row["path"]+"_ttyx/unlock"
            self.module["tunnel_controls"][first["token"]] = {}
            clock.return_value += 86399
            with patch("ttyx_access.password_digest", side_effect=AssertionError("blocked login checked")):
                self.assertEqual(failure, await self.request(check, creds, 403))
            await self.request(check, creds, ip=OTHER)
            await self.register("separate", resume=True, token=different["token"])
            await self.request(different["path"]+"_ttyx/unlock", dict(creds, password="different-example"))
            clock.return_value += 1
            await self.request(check, creds)

    async def test_missing_link_budget_precedes_lookup(self):
        with patch("ttyx_access.time.time", return_value=10**9) as clock:
            for index in range(99):
                await self.request(f"/missing/{index}/", expected=404)
            await self.request("/testgroup")
            last = await self.request("/missing", expected=404)
            self.restart()
            clock.return_value += 86399
            with patch.object(self.app.access, "resolve", side_effect=AssertionError("blocked link looked up")):
                self.assertEqual(last, await self.request("/testgroup", expected=404))
                await self.request("/api/sessions?agg_key=testgroup", expected=404)
            await self.request("/testgroup", ip=OTHER)
            await self.request("/")
            clock.return_value += 1
            await self.request("/testgroup")

    async def test_source_address_and_reject_partial_credentials(self):
        source = self.module["source_ip"]
        headers = {"x-forwarded-for": OTHER + ", " + ADDRESS}
        self.assertEqual(source("127.0.0.1", headers, False), "127.0.0.1")
        self.assertEqual(source("127.0.0.1", headers, True), ADDRESS)
        self.assertEqual(source("::ffff:"+ADDRESS, {}, False), ADDRESS)
        for partial in ({"username":"demo"}, {"password":"fixture"}):
            await self.request("/api/register", dict(self.pair, name="work",kind="tunnel",**partial), 400)
        self.assertEqual((await self.links("list"))["sessions"], [])

    async def test_legacy_tunnel_cannot_restore_old_link_on_reconnect(self):
        request = dict(self.pair, kind="tunnel", name="old", token="legacy")
        original = json.loads(await self.request("/api/register", request))
        self.assertEqual(original["path"], "/testgroup/legacy/")
        new = (await self.links("refresh", ["old"]))["sessions"][0]
        self.restart()
        restored = json.loads(await self.request("/api/register", request))
        self.assertEqual(restored["path"], new["path"])
        await self.request(original["path"], expected=404)
