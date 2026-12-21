#!/usr/bin/env python3
"""Local stand-in for nginx on ai.imcmontanai.ru.

Production keeps the host nginx site. This proxy listens on 127.0.0.1:8010,
asks local Django to authorize the console cookie, and forwards the browser
to the user's OpenCode port.

Each browser request is routed on its own. A keep-alive connection must not
keep piping later requests to the upstream chosen for `/_auth/handoff`.
"""

from __future__ import annotations

import argparse
import asyncio
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def _http_request(url: str, headers: dict[str, str], method: str = "GET") -> tuple[int, dict[str, str], bytes]:
    request = Request(url, method=method)
    for key, value in headers.items():
        request.add_header(key, value)
    try:
        with urlopen(request, timeout=15) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except Exception as exc:
        status = int(getattr(exc, "code", 502) or 502)
        body = b""
        if hasattr(exc, "read"):
            try:
                body = exc.read()
            except Exception:
                body = b""
        headers_out = {}
        if hasattr(exc, "headers") and exc.headers is not None:
            headers_out = {k.lower(): v for k, v in exc.headers.items()}
        return status, headers_out, body


async def _read_headers(reader: asyncio.StreamReader) -> tuple[str, dict[str, str], bytes]:
    raw = await reader.readuntil(b"\r\n\r\n")
    head, _, rest = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    request_line = lines[0]
    headers = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        headers[key.strip().lower()] = value.strip()
    return request_line, headers, rest


async def _read_body(reader: asyncio.StreamReader, headers: dict[str, str], rest: bytes) -> bytes:
    length_raw = headers.get("content-length")
    if length_raw is None:
        return b""
    need = int(length_raw)
    body = rest
    while len(body) < need:
        chunk = await reader.read(need - len(body))
        if not chunk:
            break
        body += chunk
    return body[:need]


def _is_websocket(headers: dict[str, str]) -> bool:
    upgrade = headers.get("upgrade", "").lower()
    connection = headers.get("connection", "").lower()
    return upgrade == "websocket" and "upgrade" in connection


async def _pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await src.read(65536)
            if not chunk:
                break
            dst.write(chunk)
            await dst.drain()
    except Exception:
        pass
    finally:
        try:
            dst.close()
        except Exception:
            pass


async def _proxy_one(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    host: str,
    port: int,
    request_line: str,
    headers: dict[str, str],
    body: bytes,
    extra_headers: dict[str, str] | None = None,
) -> None:
    upstream_reader, upstream_writer = await asyncio.open_connection(host, port)
    out_headers = dict(headers)
    if extra_headers:
        out_headers.update({k.lower(): v for k, v in extra_headers.items()})
    websocket = _is_websocket(headers)
    out_headers["host"] = f"{host}:{port}"
    if websocket:
        out_headers["connection"] = "upgrade"
    else:
        out_headers["connection"] = "close"
        out_headers.pop("upgrade", None)
    payload = [request_line]
    for key, value in out_headers.items():
        if key == "content-length" or key not in HOP_BY_HOP or key in {"upgrade", "connection"}:
            payload.append(f"{key}: {value}")
    upstream_writer.write(("\r\n".join(payload) + "\r\n\r\n").encode("iso-8859-1") + body)
    await upstream_writer.drain()

    if websocket:
        await asyncio.gather(_pump(reader, upstream_writer), _pump(upstream_reader, writer))
        return

    try:
        status_line = await upstream_reader.readline()
        if not status_line:
            await _plain(writer, 502, "console upstream closed")
            return
        response_headers: list[tuple[str, str]] = []
        while True:
            line = await upstream_reader.readline()
            if line in {b"\r\n", b"\n", b""}:
                break
            decoded = line.decode("iso-8859-1").rstrip("\r\n")
            if ":" not in decoded:
                continue
            name, value = decoded.split(":", 1)
            response_headers.append((name.strip(), value.strip()))
        writer.write(status_line if status_line.endswith(b"\r\n") else status_line.rstrip() + b"\r\n")
        length = None
        chunked = False
        for name, value in response_headers:
            lower = name.lower()
            if lower in HOP_BY_HOP:
                if lower == "transfer-encoding" and "chunked" in value.lower():
                    chunked = True
                    writer.write(f"{name}: {value}\r\n".encode("latin1"))
                continue
            if lower == "content-length":
                length = int(value)
            writer.write(f"{name}: {value}\r\n".encode("latin1"))
        writer.write(b"Connection: close\r\n\r\n")
        await writer.drain()
        if chunked:
            while True:
                line = await upstream_reader.readline()
                if not line:
                    break
                writer.write(line)
                size = int(line.split(b";", 1)[0].strip() or b"0", 16)
                if size == 0:
                    trailer = await upstream_reader.readline()
                    writer.write(trailer or b"\r\n")
                    break
                data = await upstream_reader.readexactly(size + 2)
                writer.write(data)
                await writer.drain()
            return
        remaining = length
        while True:
            if remaining is not None:
                if remaining <= 0:
                    break
                chunk = await upstream_reader.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            else:
                chunk = await upstream_reader.read(65536)
                if not chunk:
                    break
            writer.write(chunk)
            await writer.drain()
    finally:
        try:
            upstream_writer.close()
        except Exception:
            pass
        try:
            writer.close()
        except Exception:
            pass


async def handle_client(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    django_base: str,
    app_base: str,
) -> None:
    try:
        request_line, headers, rest = await _read_headers(reader)
        parts = request_line.split()
        if len(parts) < 2:
            writer.close()
            return
        method, target = parts[0], parts[1]
        path = urlsplit(target).path or "/"
        body = await _read_body(reader, headers, rest)
        if path.startswith("/_auth/handoff"):
            parsed = urlsplit(django_base)
            await _proxy_one(
                reader,
                writer,
                parsed.hostname or "127.0.0.1",
                parsed.port or 8000,
                request_line,
                headers,
                body,
            )
            return
        cookie = headers.get("cookie", "")
        status, auth_headers, _body = await asyncio.to_thread(
            _http_request,
            django_base.rstrip("/") + "/_internal/ai-console/auth/",
            {
                "Cookie": cookie,
                "X-Ai-Console-Internal": "1",
            },
        )
        if status == 401:
            await _redirect(writer, app_base.rstrip("/") + "/accounts/login/?next=/ai-console/")
            return
        if status == 403:
            await _redirect(writer, app_base.rstrip("/") + "/ai-console/?next=" + path)
            return
        if status != 200:
            await _plain(writer, 502, "console auth failed")
            return
        port = auth_headers.get("x-upstream-port", "")
        authorization = auth_headers.get("x-upstream-auth", "")
        if not port.isdigit() or not authorization:
            await _plain(writer, 502, "console auth missing upstream")
            return
        await _proxy_one(
            reader,
            writer,
            "127.0.0.1",
            int(port),
            request_line,
            headers,
            body,
            extra_headers={"authorization": authorization},
        )
    except Exception:
        try:
            writer.close()
        except Exception:
            pass


async def _redirect(writer: asyncio.StreamWriter, location: str) -> None:
    body = b""
    writer.write(
        (
            "HTTP/1.1 302 Found\r\n"
            f"Location: {location}\r\n"
            "Content-Length: 0\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        + body
    )
    await writer.drain()
    writer.close()


async def _plain(writer: asyncio.StreamWriter, status: int, message: str) -> None:
    body = message.encode("utf-8")
    writer.write(
        (
            f"HTTP/1.1 {status} Error\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        + body
    )
    await writer.drain()
    writer.close()


async def main_async(listen_host: str, listen_port: int, django_base: str, app_base: str) -> None:
    server = await asyncio.start_server(
        lambda reader, writer: handle_client(
            reader, writer, django_base=django_base, app_base=app_base
        ),
        listen_host,
        listen_port,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, default=8010)
    parser.add_argument("--django-base", default="http://127.0.0.1:8000")
    parser.add_argument("--app-base", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    asyncio.run(main_async(args.listen_host, args.listen_port, args.django_base, args.app_base))


if __name__ == "__main__":
    main()
