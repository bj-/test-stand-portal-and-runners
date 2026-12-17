"""Local sleep gateway. Routes and the stand-scoped key stay on the host."""
import asyncio
import json
import logging
import re
import sys
import time
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def local(address):
    host, port = address
    if not ip_address(host).is_loopback or not 0 < port <= 65535:
        raise ValueError("expected a loopback endpoint")
    return host, port


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def reply(writer, loading=False):
    text = "Стенд запускается. Страница откроется автоматически." if loading else "Стенд недоступен. Проверьте состояние в Test Portal."
    refresh = '<meta http-equiv="refresh" content="3">' if loading else ""
    body = (f'<!doctype html><html lang="ru"><meta charset="utf-8">{refresh}'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Test Portal</title><style>body{margin:12vh 8vw;font:18px system-ui;color:#405268;'
            'background:#f5f8fc}b{display:block;font-size:24px;margin:0 0 12px;color:#1559af}</style>'
            f'<b>Test Portal</b>{text}</html>').encode()
    status = "200 OK" if loading else "503 Service Unavailable"
    writer.write((f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
                  f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n").encode() + body)
    await writer.drain()


class Gateway:
    def __init__(self, config):
        self.url = config["pulse"]
        if urlsplit(self.url).scheme != "http" or not ip_address(urlsplit(self.url).hostname).is_loopback:
            raise ValueError("use local Portal")
        self.key = Path(config["key_file"]).read_text(encoding="utf8").strip()
        self.client = build_opener(ProxyHandler({}), NoRedirect())
        self.phase = "unknown"
        self.lock = asyncio.Lock()
        self.active = 0
        self.touched = False
        self.next_poll = 0
        self.online = False

    def exchange(self, body):
        request = Request(self.url, data=json.dumps(body).encode(),
                          headers={"X-Stand-Key": self.key, "Content-Type": "application/json"})
        with self.client.open(request, timeout=6) as response:
            return json.load(response)["phase"]

    async def pulse(self, wake=False):
        async with self.lock:
            if wake and time.monotonic() < self.next_poll:
                return
            body = dict(active=bool(self.active), touched=self.touched, wake=wake)
            self.touched = False
            try:
                phase = await asyncio.to_thread(self.exchange, body)
                if phase != self.phase or not self.online:
                    logging.info("stand %s", phase)
                self.online = True
                self.phase = phase
                self.next_poll = time.monotonic() + (0.8 if wake else 0)
            except (ValueError, OSError, KeyError, TypeError) as error:
                if self.online:
                    logging.warning("portal unavailable %s", type(error).__name__)
                self.online = False
                self.touched = True
                self.next_poll = time.monotonic() + 1

    async def serve(self, route, reader, writer):
        upstream = None
        tasks = []
        counted = False
        http = route.get("protocol", "http") == "http"
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 20) if http else b""
            line = head.partition(b"\r\n")[0].split()
            ignored = (http and len(line) == 3 and line[0] in (b"GET", b"HEAD")
                       and line[1].partition(b"?")[0].decode("latin1") in route.get("ignore", ()))
            document = (http and len(line) == 3 and line[0] == b"GET"
                        and re.search(rb"\r\nsec-fetch-dest: (document|iframe)\r\n", head.lower())
                        and b"text/html" in head.lower())
            if not ignored:
                self.active += 1
                self.touched = counted = True
            # Synchronize with an idle pulse already in flight before admitting traffic.
            async with self.lock:
                pass
            deadline = time.monotonic() + 105
            while self.phase != "ready" and self.online and not ignored:
                await self.pulse(True)
                if self.phase == "ready":
                    break
                if self.phase not in ("sleeping", "waking", "unknown") or time.monotonic() > deadline:
                    if http:
                        await reply(writer)
                    return
                if document and self.phase in ("sleeping", "waking"):
                    await reply(writer, True)
                    return
                await asyncio.sleep(1)
            if ignored and self.phase != "ready":
                await reply(writer)
                return
            try:
                remote, upstream = await asyncio.wait_for(asyncio.open_connection(*local(route["to"])), 5)
            except (OSError, TimeoutError):
                if http:
                    await reply(writer)
                return
            # No retries once bytes have been handed to the backend, even for a failed POST.
            if ignored:
                # A subsequent user request must open its own counted connection.
                head = re.sub(rb"(?im)^connection:[^\r\n]*\r\n", b"", head)
                head = head[:-2] + b"Connection: close\r\n\r\n"
            upstream.write(head)
            tasks = [asyncio.create_task(copy(reader, upstream)), asyncio.create_task(copy(remote, writer))]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            if tasks[1] not in done:
                await asyncio.wait_for(tasks[1], 120)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            if upstream:
                upstream.close()
            writer.close()
            if counted:
                self.active -= 1
                self.touched = True


async def main(path):
    config = json.loads(path.read_text(encoding="utf8"))
    gate = Gateway(config)
    listeners = []
    for route in config["routes"]:
        local(route["to"])
        listeners.append(await asyncio.start_server(
            lambda r, w, route=route: gate.serve(route, r, w), *local(route["listen"]), start_serving=False))
    await gate.pulse()
    for server in listeners:
        await server.start_serving()
    logging.info("listening on %d endpoints", len(listeners))
    while True:
        await asyncio.sleep(10)
        await gate.pulse()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    asyncio.run(main(Path(sys.argv[1]) if len(sys.argv) == 2 else Path(__file__).with_suffix(".json")))
