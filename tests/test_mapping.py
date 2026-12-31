"""Exercise real proxy and client sockets with a harmless HTTP fixture instead of a shell."""
import asyncio
import gc
import weakref
import json
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MappingTest(unittest.IsolatedAsyncioTestCase):
    async def test_pending_tunnel_survives_garbage_collection(self):
        client = runpy.run_path(str(ROOT / "bin/cc-tunnel-client.py"))
        tunnel = client["TunnelClient"]("localhost", 9999, False, "fixture", 1234)
        waiting = []
        completed = asyncio.Event()

        async def connect(conn_id):
            gate = asyncio.get_running_loop().create_future()
            waiting.append(weakref.ref(gate))
            await gate
            completed.set()

        tunnel._handle_connect = connect
        reader = asyncio.StreamReader()
        frame = client["ws_encode_frame"]
        reader.feed_data(frame(b'{"action":"connect","conn_id":"fixture"}', opcode=1))
        reader.feed_data(frame(b"", opcode=8))
        await tunnel._control_loop(reader, None)
        await asyncio.sleep(0)
        gc.collect()
        self.assertIsNotNone(waiting[0]())
        waiting[0]().set_result(None)
        await asyncio.wait_for(completed.wait(), 1)
        await asyncio.sleep(0)
        self.assertFalse(tunnel._connections)

    async def test_mapping(self):
        proxy = runpy.run_path(str(ROOT / 'bin/cc-proxy-server.py'))
        client = runpy.run_path(str(ROOT / 'bin/cc-tunnel-client.py'))
        async def fixture(reader, writer):
            await reader.readuntil(b'\r\n\r\n')
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\ndemo')
            await writer.drain()
            writer.close()
        with tempfile.TemporaryDirectory() as tmp:
            app = proxy['ProxyServer'](0,'',str(ROOT/'config/ttyd/index.html'),tmp,str(ROOT/'config/homepage'))
            async with await asyncio.start_server(app.handle_client, '127.0.0.1', 0) as server, \
                    await asyncio.start_server(fixture, '127.0.0.1', 0) as backend:
                port = server.sockets[0].getsockname()[1]
                async def request(path, data=None):
                    r,w = await asyncio.open_connection('127.0.0.1', port)
                    method = "POST" if data is not None else "GET"
                    body = json.dumps(data).encode() if data is not None else b''
                    w.write(f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(body)}\r\n\r\n".encode()+body)
                    await w.drain()
                    response = await asyncio.wait_for(r.read(),5)
                    w.close()
                    self.assertTrue(response.startswith(b'HTTP/1.1 200'),response[:60])
                    return response.split(b'\r\n\r\n',1)[1]
                for index in range(2):
                    keys = json.loads(await request('/api/agg/new',{}))
                    result = json.loads(await request('/api/register',dict(keys,kind='tunnel',name='work')))
                    if index == 0:
                        first = result
                self.assertEqual(len(proxy['ttyd_sessions']),2)
                tunnel = client['TunnelClient']('127.0.0.1',port,False,first['token'],backend.sockets[0].getsockname()[1])
                task = asyncio.create_task(tunnel.run())
                try:
                    for _ in range(100):
                        if first['token'] in proxy['tunnel_controls']:
                            break
                        await asyncio.sleep(.01)
                    self.assertEqual(await request(first['path']),b'demo')
                finally:
                    tunnel.shutdown()
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
