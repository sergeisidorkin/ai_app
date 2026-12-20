#!/usr/bin/env python3
"""Brand the personal OpenCode web UI without modifying the OpenCode binary.

The proxy listens on the published container port, forwards API traffic to
the local OpenCode server, replaces tab icons, and injects a small overlay
that hides the OpenCode wordmark on the new-session screen.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}

ICON_MAP = {
    "/favicon.ico": "favicon-32.png",
    "/icons/favicon-32.png": "favicon-32.png",
    "/icons/favicon-96.png": "favicon-96.png",
    "/icons/apple-touch-icon.png": "apple-touch-icon.png",
    "/icons/icon-192.png": "icon-192.png",
    "/icons/icon-512.png": "icon-512.png",
    "/icons/maskable-192.png": "icon-192.png",
    "/icons/maskable-512.png": "icon-512.png",
}

BRAND_PREFIX = "/imc-brand/"
TITLE_RE = re.compile(r"<title\b[^>]*>[\s\S]*?</title\s*>", re.I)
APPLE_TITLE_RE = re.compile(
    r'(<meta\b[^>]*\bname\s*=\s*["\']apple-mobile-web-app-title["\'][^>]*\bcontent\s*=\s*["\'])([^"\']*)(["\'])',
    re.I,
)
ICON_HREF_RE = re.compile(
    r'(<link\b[^>]*\brel\s*=\s*["\'][^"\']*\bicon\b[^"\']*["\'][^>]*\bhref\s*=\s*["\'])([^"\']+)(["\'])',
    re.I,
)
APPLE_ICON_RE = re.compile(
    r'(<link\b[^>]*\brel\s*=\s*["\']apple-touch-icon["\'][^>]*\bhref\s*=\s*["\'])([^"\']+)(["\'])',
    re.I,
)


def load_product_name(branding_dir: Path) -> str:
    brand_file = branding_dir / "brand.yaml"
    name = "IMC Montan AI"
    if brand_file.is_file():
        for raw in brand_file.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if line.startswith("productName:"):
                value = line.split(":", 1)[1].strip().strip("'\"")
                if value:
                    name = value
    return name


def rewrite_html(html: str, product_name: str) -> str:
    escaped = (
        product_name.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    html = TITLE_RE.sub(f"<title>{escaped}</title>", html, count=1)
    html = APPLE_TITLE_RE.sub(rf"\1{escaped}\3", html, count=1)
    def branded_icon(match: re.Match[str]) -> str:
        href = match.group(2)
        name = Path(href).name
        mapped = {
            "favicon-32.png": "favicon-32.png",
            "favicon-96.png": "favicon-96.png",
            "favicon.ico": "favicon-32.png",
        }.get(name, "favicon-32.png")
        return f"{match.group(1)}/imc-brand/{mapped}{match.group(3)}"

    html = ICON_HREF_RE.sub(branded_icon, html)
    html = APPLE_ICON_RE.sub(r"\1/imc-brand/apple-touch-icon.png\3", html)
    snippet = '<script src="/imc-brand/overlay.js"></script>'
    if snippet not in html:
        if re.search(r"</head\s*>", html, flags=re.I):
            html = re.sub(r"</head\s*>", snippet + "</head>", html, count=1, flags=re.I)
        elif re.search(r"</html\s*>", html, flags=re.I):
            html = re.sub(r"</html\s*>", snippet + "</html>", html, count=1, flags=re.I)
        else:
            html = html + snippet
    return html


def rewrite_manifest(raw: bytes, product_name: str) -> bytes:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return raw
    if not isinstance(data, dict):
        return raw
    data["name"] = product_name
    data["short_name"] = product_name
    icons = data.get("icons")
    if isinstance(icons, list):
        for icon in icons:
            if not isinstance(icon, dict):
                continue
            src = str(icon.get("src") or "")
            filename = Path(src).name
            mapped = {
                "icon-192.png": "icon-192.png",
                "icon-512.png": "icon-512.png",
                "maskable-192.png": "icon-192.png",
                "maskable-512.png": "icon-512.png",
                "apple-touch-icon.png": "apple-touch-icon.png",
            }.get(filename)
            if mapped:
                icon["src"] = f"/imc-brand/{mapped}"
    return (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def content_type_for(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    if path.suffix == ".js":
        return "text/javascript; charset=utf-8"
    if path.suffix == ".svg":
        return "image/svg+xml"
    if path.suffix == ".png":
        return "image/png"
    if path.suffix == ".ico":
        return "image/x-icon"
    return guessed or "application/octet-stream"


class BrandProxy:
    def __init__(
        self,
        branding_dir: Path,
        upstream_host: str,
        upstream_port: int,
    ) -> None:
        self.branding_dir = branding_dir
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.product_name = load_product_name(branding_dir)

    def branding_file(self, name: str) -> Path | None:
        if not name or "/" in name or name in {".", ".."}:
            return None
        path = (self.branding_dir / name).resolve()
        try:
            path.relative_to(self.branding_dir.resolve())
        except ValueError:
            return None
        if path.is_file():
            return path
        return None

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._handle(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request_line = await reader.readline()
        if not request_line:
            return
        try:
            method, target, version = request_line.decode("latin1").rstrip("\r\n").split(" ", 2)
        except ValueError:
            await self._send_status(writer, 400, b"Bad Request")
            return
        headers = await self._read_headers(reader)
        path = urlsplit(target).path or "/"
        if self._is_websocket(headers):
            await self._tunnel(reader, writer, request_line, headers)
            return
        local = self._local_file(path)
        if local is not None:
            await self._send_file(writer, method, local)
            return
        body = await self._read_body(reader, headers)
        await self._proxy_http(writer, method, target, version, headers, body)

    async def _read_headers(self, reader: asyncio.StreamReader) -> list[tuple[str, str]]:
        headers: list[tuple[str, str]] = []
        while True:
            line = await reader.readline()
            if line in {b"", b"\r\n", b"\n"}:
                break
            decoded = line.decode("latin1").rstrip("\r\n")
            if ":" not in decoded:
                continue
            name, value = decoded.split(":", 1)
            headers.append((name.strip(), value.strip()))
        return headers

    def _header(self, headers: list[tuple[str, str]], name: str) -> str:
        wanted = name.lower()
        for key, value in headers:
            if key.lower() == wanted:
                return value
        return ""

    def _is_websocket(self, headers: list[tuple[str, str]]) -> bool:
        connection = self._header(headers, "Connection").lower()
        upgrade = self._header(headers, "Upgrade").lower()
        return "upgrade" in connection and upgrade == "websocket"

    def _local_file(self, path: str) -> Path | None:
        if path in ICON_MAP:
            return self.branding_file(ICON_MAP[path])
        if path.startswith(BRAND_PREFIX):
            return self.branding_file(path[len(BRAND_PREFIX) :])
        return None

    async def _read_body(self, reader: asyncio.StreamReader, headers: list[tuple[str, str]]) -> bytes:
        length = self._header(headers, "Content-Length")
        if length:
            return await reader.readexactly(int(length))
        if self._header(headers, "Transfer-Encoding").lower() == "chunked":
            chunks = bytearray()
            while True:
                size_line = await reader.readline()
                size = int(size_line.split(b";", 1)[0].strip() or b"0", 16)
                if size == 0:
                    while True:
                        trailer = await reader.readline()
                        if trailer in {b"", b"\r\n", b"\n"}:
                            break
                    break
                chunks.extend(await reader.readexactly(size))
                await reader.readexactly(2)
            return bytes(chunks)
        return b""

    async def _read_response_body(
        self, reader: asyncio.StreamReader, headers: list[tuple[str, str]]
    ) -> bytes:
        length = self._header(headers, "Content-Length")
        if length:
            return await reader.readexactly(int(length))
        if self._header(headers, "Transfer-Encoding").lower() == "chunked":
            return await self._read_body(reader, headers)
        return await reader.read()

    async def _proxy_http(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        target: str,
        version: str,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> None:
        upstream_reader, upstream_writer = await asyncio.open_connection(
            self.upstream_host, self.upstream_port
        )
        try:
            path = urlsplit(target).path or "/"
            maybe_document = method.upper() in {"GET", "HEAD"} and not path.startswith("/api/")
            upstream_method = "GET" if maybe_document and method.upper() == "HEAD" else method
            out_headers = []
            for name, value in headers:
                lower = name.lower()
                if lower in HOP_BY_HOP or lower == "host":
                    continue
                if maybe_document and lower in {"accept-encoding", "if-none-match"}:
                    continue
                out_headers.append((name, value))
            out_headers.append(("Host", f"{self.upstream_host}:{self.upstream_port}"))
            out_headers.append(("Connection", "close"))
            if maybe_document:
                out_headers.append(("Accept-Encoding", "identity"))
            if body:
                out_headers = [(n, v) for n, v in out_headers if n.lower() != "content-length"]
                out_headers.append(("Content-Length", str(len(body))))
            request = [f"{upstream_method} {target} {version}\r\n"]
            request.extend(f"{name}: {value}\r\n" for name, value in out_headers)
            request.append("\r\n")
            upstream_writer.write("".join(request).encode("latin1") + body)
            await upstream_writer.drain()

            status_line = await upstream_reader.readline()
            if not status_line:
                await self._send_status(writer, 502, b"Bad Gateway")
                return
            response_headers = await self._read_headers(upstream_reader)
            content_type = self._header(response_headers, "Content-Type").lower()
            if "text/html" in content_type or path.endswith("manifest.webmanifest"):
                payload = await self._read_response_body(upstream_reader, response_headers)
                if "text/html" in content_type:
                    payload = rewrite_html_bytes(payload, self.product_name)
                    out_type = "text/html; charset=utf-8"
                else:
                    payload = rewrite_manifest(payload, self.product_name)
                    out_type = "application/manifest+json"
                await self._send_bytes(
                    writer,
                    status_line,
                    response_headers,
                    payload,
                    content_type=out_type,
                    drop_etag=True,
                    method=method,
                )
                return
            await self._stream_response(writer, status_line, response_headers, upstream_reader)
        finally:
            upstream_writer.close()
            try:
                await upstream_writer.wait_closed()
            except Exception:
                pass

    async def _stream_response(
        self,
        writer: asyncio.StreamWriter,
        status_line: bytes,
        headers: list[tuple[str, str]],
        upstream_reader: asyncio.StreamReader,
    ) -> None:
        writer.write(status_line)
        length = None
        chunked = False
        for name, value in headers:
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
                    rest = await upstream_reader.read()
                    if rest:
                        writer.write(rest)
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
                remaining -= len(chunk)
            else:
                chunk = await upstream_reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()

    async def _tunnel(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        request_line: bytes,
        headers: list[tuple[str, str]],
    ) -> None:
        upstream_reader, upstream_writer = await asyncio.open_connection(
            self.upstream_host, self.upstream_port
        )
        try:
            upstream_writer.write(request_line)
            for name, value in headers:
                if name.lower() == "host":
                    upstream_writer.write(
                        f"Host: {self.upstream_host}:{self.upstream_port}\r\n".encode("latin1")
                    )
                else:
                    upstream_writer.write(f"{name}: {value}\r\n".encode("latin1"))
            upstream_writer.write(b"\r\n")
            await upstream_writer.drain()

            async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
                try:
                    while True:
                        chunk = await src.read(65536)
                        if not chunk:
                            break
                        dst.write(chunk)
                        await dst.drain()
                except (ConnectionResetError, BrokenPipeError):
                    pass
                finally:
                    try:
                        dst.close()
                    except Exception:
                        pass

            await asyncio.gather(
                pump(reader, upstream_writer),
                pump(upstream_reader, writer),
            )
        finally:
            upstream_writer.close()
            try:
                await upstream_writer.wait_closed()
            except Exception:
                pass

    async def _send_file(self, writer: asyncio.StreamWriter, method: str, path: Path) -> None:
        payload = path.read_bytes()
        headers = [
            ("Content-Type", content_type_for(path)),
            ("Content-Length", str(len(payload))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Connection", "close"),
        ]
        writer.write(b"HTTP/1.1 200 OK\r\n")
        for name, value in headers:
            writer.write(f"{name}: {value}\r\n".encode("latin1"))
        writer.write(b"\r\n")
        if method.upper() != "HEAD":
            writer.write(payload)
        await writer.drain()

    async def _send_bytes(
        self,
        writer: asyncio.StreamWriter,
        status_line: bytes,
        headers: list[tuple[str, str]],
        payload: bytes,
        content_type: str,
        drop_etag: bool,
        method: str = "GET",
    ) -> None:
        writer.write(status_line)
        for name, value in headers:
            lower = name.lower()
            if lower in HOP_BY_HOP or lower in {"content-length", "content-encoding", "content-type"}:
                continue
            if drop_etag and lower == "etag":
                continue
            writer.write(f"{name}: {value}\r\n".encode("latin1"))
        writer.write(f"Content-Type: {content_type}\r\n".encode("latin1"))
        writer.write(f"Content-Length: {len(payload)}\r\n".encode("latin1"))
        writer.write(b"Cache-Control: no-cache\r\n")
        writer.write(b"Connection: close\r\n\r\n")
        if method.upper() != "HEAD":
            writer.write(payload)
        await writer.drain()

    async def _send_status(self, writer: asyncio.StreamWriter, status: int, message: bytes) -> None:
        writer.write(f"HTTP/1.1 {status} {message.decode('ascii')}\r\n".encode("latin1"))
        writer.write(b"Content-Type: text/plain; charset=utf-8\r\n")
        writer.write(f"Content-Length: {len(message)}\r\n".encode("latin1"))
        writer.write(b"Connection: close\r\n\r\n")
        writer.write(message)
        await writer.drain()


def rewrite_html_bytes(payload: bytes, product_name: str) -> bytes:
    try:
        html = payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload
    return rewrite_html(html, product_name).encode("utf-8")


async def serve(args: argparse.Namespace) -> None:
    branding_dir = Path(args.branding_dir)
    if not branding_dir.is_dir():
        raise SystemExit(f"branding directory is missing: {branding_dir}")
    proxy = BrandProxy(branding_dir, args.upstream_host, args.upstream_port)
    server = await asyncio.start_server(proxy.handle, args.listen_host, args.listen_port)
    async with server:
        await server.serve_forever()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen-host", default=os.environ.get("OPENCODE_BRAND_HOST", "0.0.0.0"))
    parser.add_argument("--listen-port", type=int, default=int(os.environ.get("OPENCODE_PORT", "4096")))
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=4097)
    parser.add_argument(
        "--branding-dir",
        default=os.environ.get("OPENCODE_BRANDING_DIR", "/usr/local/share/opencode-brand"),
    )
    return parser.parse_args()


def main() -> None:
    asyncio.run(serve(parse_args()))


if __name__ == "__main__":
    main()
