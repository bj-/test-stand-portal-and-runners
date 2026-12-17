import asyncio
import importlib.util
from pathlib import Path

import pytest


def gateway(tmp_path):
    path = Path(__file__).resolve().parents[2] / "agent/sleep_gateway.py"
    spec = importlib.util.spec_from_file_location("sleep_gateway", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    key = tmp_path / "key"
    key.write_text("a"*48)
    service = module.Gateway(dict(pulse="http://127.0.0.1:8000", key_file=str(key)))
    service.phase = "asleep"
    service.online = True
    return service


@pytest.mark.parametrize("mode", ["post", "broken", "web", "ignored", "manual", "tcp"])
def test_sleep_proxy(tmp_path, mode):
    gate = gateway(tmp_path)
    events, forwarded = [], []

    def exchange(body):
        events.append(body)
        return {"manual":"stopped", "web":"waking"}.get(mode, "ready")

    gate.exchange = exchange

    async def check():
        async def backend(reader, writer):
            if mode == "tcp":
                writer.write(b"welcome")
            else:
                await reader.readuntil(b"\r\n\r\n")
                forwarded.append(await reader.readexactly(4))
                if mode != "broken":
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(backend, "127.0.0.1", 0) as origin:
            route = dict(to=origin.sockets[0].getsockname(), ignore=["/health"],
                         protocol="tcp" if mode == "tcp" else "http")
            async with await asyncio.start_server(lambda r,w:gate.serve(route,r,w), "127.0.0.1", 0) as proxy:
                async def request(i):
                    reader, writer = await asyncio.open_connection(*proxy.sockets[0].getsockname())
                    if mode == "web":
                        writer.write(b"GET / HTTP/1.1\r\nSec-Fetch-Dest: document\r\nAccept: text/html\r\n\r\n")
                    elif mode == "ignored":
                        writer.write(b"GET /health HTTP/1.1\r\n\r\n")
                    elif mode != "tcp":
                        writer.write(b"POST / HTTP/1.1\r\nContent-Length: 4\r\n\r\n%04d" % i)
                    await writer.drain()
                    result = await reader.read()
                    writer.close()
                    return result
                responses = await asyncio.gather(*(request(i) for i in range(4)))
        assert len(events) == (0 if mode == "ignored" else 1)
        assert gate.active == 0
        if mode in ("post","broken"):
            assert sorted(forwarded) == [b"0000",b"0001",b"0002",b"0003"]
            assert all(not item if mode == "broken" else item.endswith(b"ok") for item in responses)
        elif mode == "tcp":
            assert responses == [b"welcome"] * 4
        elif mode == "web":
            assert all(b"refresh" in item for item in responses)
        else:
            assert all(b"503" in item for item in responses)

    asyncio.run(asyncio.wait_for(check(), 6))
