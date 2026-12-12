#!/usr/bin/env python3
"""Forward 127.0.0.1:PORT to a local Edge node, setting Host on every request.

Requests and responses are parsed only far enough to rewrite headers and to
find where each body ends (Content-Length, chunked, or connection close);
bodies are streamed as they arrive, so SSE and chunked streaming pass
through. Host is set to the router domain; Origin and Referer naming the
listen address are mapped to the domain, and Location naming the domain is
mapped back. After an Upgrade, both directions are spliced raw (WebSocket).
"""

import argparse
import asyncio
import collections
import json
import os
import re
import signal
import sys
import time
import urllib.request



def log(handle, **event):
    if handle:
        handle.write(json.dumps({"t": round(time.time(), 6), **event}) + "\n")
        handle.flush()


async def copy_body(reader, writer, headers):
    length = headers.get(b"content-length")
    if headers.get(b"transfer-encoding", b"").lower().endswith(b"chunked"):
        while True:
            line = await reader.readuntil(b"\r\n")
            writer.write(line)
            size = int(line.split(b";")[0].strip(), 16)
            if size == 0:
                while True:
                    trailer = await reader.readuntil(b"\r\n")
                    writer.write(trailer)
                    if trailer == b"\r\n":
                        return
            writer.write(await reader.readexactly(size + 2))
            await writer.drain()
    elif length:
        remaining = int(length)
        while remaining:
            chunk = await reader.read(min(remaining, 1 << 16))
            if not chunk:
                raise asyncio.IncompleteReadError(b"", remaining)
            writer.write(chunk)
            remaining -= len(chunk)
            await writer.drain()


async def splice(reader, writer):
    try:
        while chunk := await reader.read(1 << 16):
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            writer.write_eof()
        except (OSError, RuntimeError):
            pass


SEEN = set()


async def tail(path, match, workload=None):
    """Echo node-log lines about this router or its instances (guest output).

    Instances are learned from x-edge-instance-id and, with `workload`, from
    the node's spawn spans, so a guest that dies before answering (no
    instance header) still has its stderr echoed.
    """
    spawned = re.compile(r'workload=' + re.escape(workload) + r'@\S* instance_id="?([0-9a-f-]{36})') if workload else None
    try:
        handle = open(path, "rb")
    except OSError:
        return
    handle.seek(0, os.SEEK_END)
    pending = b""
    while True:
        chunk = handle.read(1 << 16)
        if not chunk:
            await asyncio.sleep(0.2)
            continue
        pending += chunk
        *lines, pending = pending.split(b"\n")
        for line in lines:
            text = line.decode(errors="replace")
            if spawned and (found := spawned.search(re.sub(r"\x1b\[[0-9;]*m", "", text))):
                SEEN.add(found.group(1))
            if match in text or any(instance in text for instance in SEEN):
                print(text, flush=True)


async def responses(reader, writer, events, methods, local, domain):
    """Copy responses back, mapping the router domain in Location to the test's address."""
    try:
        while True:
            try:
                head = await reader.readuntil(b"\r\n\r\n")
            except asyncio.IncompleteReadError as error:
                writer.write(error.partial)
                break
            lines = head[:-4].split(b"\r\n")
            status = int(lines[0].split()[1]) if len(lines[0].split()) > 1 else 0
            headers = {}
            out = [lines[0]]
            for line in lines[1:]:
                name, _, value = line.partition(b":")
                key = name.strip().lower()
                headers[key] = value.strip()
                if key in (b"location", b"content-location", b"access-control-allow-origin"):
                    line = name + b": " + value.strip().replace(b"://" + domain, b"://" + local)
                out.append(line)
            if request_id := headers.get(b"x-wasmer-request-id") or headers.get(b"x-edge-request-id"):
                log(events, event="response", status=status, request_id=request_id.decode(errors="replace"))
            if instance := headers.get(b"x-edge-instance-id"):
                SEEN.add(instance.decode(errors="replace"))
                log(events, event="instance", instance_id=instance.decode(errors="replace"))
            writer.write(b"\r\n".join(out) + b"\r\n\r\n")
            await writer.drain()
            if status == 101:
                await splice(reader, writer)
                return
            if 100 <= status < 200:
                continue
            method = methods.popleft() if methods else b"GET"
            if method == b"HEAD" or status in (204, 304):
                continue
            if b"content-length" in headers or headers.get(b"transfer-encoding", b"").lower().endswith(b"chunked"):
                await copy_body(reader, writer, headers)
                await writer.drain()
            else:
                await splice(reader, writer)
                return
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        writer.close()


async def requests(reader, writer, host, events, methods, local):
    while True:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            break
        lines = head[:-4].split(b"\r\n")
        methods.append(lines[0].split(b" ", 1)[0])
        headers = {}
        out = [lines[0]]
        for line in lines[1:]:
            name, _, value = line.partition(b":")
            key = name.strip().lower()
            headers[key] = value.strip()
            if key == b"host":
                continue
            if key in (b"origin", b"referer"):
                line = name + b": " + value.strip().replace(b"://" + local, b"://" + host)
            out.append(line)
        out.insert(1, b"Host: " + host)
        writer.write(b"\r\n".join(out) + b"\r\n\r\n")
        log(events, event="request", line=lines[0].decode(errors="replace"))
        if b"upgrade" in headers.get(b"connection", b"").lower():
            await splice(reader, writer)
            return
        await copy_body(reader, writer, headers)
        await writer.drain()
    try:
        writer.write_eof()
    except (OSError, RuntimeError):
        pass


async def handle(client_reader, client_writer, args, events):
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection(args.upstream_host, args.upstream_port)
    except OSError as error:
        log(events, event="upstream_error", error=str(error))
        client_writer.close()
        return
    methods = collections.deque()
    local = args.listen.encode()
    back = asyncio.create_task(responses(upstream_reader, client_writer, events, methods, local, args.host.encode()))
    try:
        await requests(client_reader, upstream_writer, args.host.encode(), events, methods, local)
    except (ConnectionError, asyncio.IncompleteReadError, ValueError) as error:
        log(events, event="request_error", error=repr(error))
        upstream_writer.close()
    await back
    upstream_writer.close()


def purge(args, events):
    """Ask Edge to drop this router's instances, as the CLI would on exit."""
    request = urllib.request.Request(
        f"http://{args.upstream_host}:{args.upstream_port}/",
        headers={"Host": args.host, "x-edge-purge-instances": "1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            log(events, event="purge", status=response.status)
    except Exception as error:  # noqa: BLE001 - best effort; record what happened
        log(events, event="purge", error=repr(error))


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", required=True, help="HOST:PORT to serve")
    parser.add_argument("--host", required=True, help="Host header Edge routes on")
    parser.add_argument("--upstream", default="127.0.0.1:9080")
    parser.add_argument("--events", help="append JSON lines here")
    parser.add_argument("--purge-on-exit", action="store_true")
    parser.add_argument("--on-exit", help="command to run after the purge (shlex string)")
    parser.add_argument("--tail-log", help="node log to echo matching lines from")
    parser.add_argument("--tail-match", default="\0", help="also echo lines containing this text")
    parser.add_argument("--tail-workload", help="package name (without version) whose spawned instances to echo")
    args = parser.parse_args()
    args.upstream_host, _, port = args.upstream.rpartition(":")
    args.upstream_port = int(port)
    listen_host, _, listen_port = args.listen.rpartition(":")
    events = open(args.events, "a") if args.events else None
    server = await asyncio.start_server(
        lambda r, w: handle(r, w, args, events), listen_host, int(listen_port), reuse_address=True,
    )
    log(events, event="listening", listen=args.listen, host=args.host, pid=os.getpid())
    if args.tail_log:
        asyncio.create_task(tail(args.tail_log, args.tail_match, args.tail_workload))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await stop.wait()
    server.close()
    if args.purge_on_exit:
        await loop.run_in_executor(None, purge, args, events)
    if args.on_exit:
        import shlex
        import subprocess
        subprocess.run(shlex.split(args.on_exit), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    log(events, event="exit")
    return 143


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
