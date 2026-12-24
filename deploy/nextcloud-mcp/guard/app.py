#!/usr/bin/env python3
"""Thin MCP Streamable HTTP guard in front of unmodified nextcloud-mcp-server.

OpenCode containers talk only to this process. Read tools are proxied.
Mutating tools are checked against Django: delete is denied, and writes to a
file open in OnlyOffice are blocked. Upstream sources are not modified.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import socket
import ssl
import sys
from http.client import HTTPConnection, HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def _load_guard_module(filename: str, module_name: str):
    path = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


office_edit = _load_guard_module("office_edit.py", "nextcloud_mcp_guard_office_edit")
office_create = _load_guard_module("office_create.py", "office_create")

LISTEN_HOST = os.environ.get("MCP_GUARD_LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("MCP_GUARD_LISTEN_PORT", "4050"))
UPSTREAM_URL = os.environ.get("MCP_GUARD_UPSTREAM_URL", "http://nextcloud-mcp:8000").rstrip("/")
DJANGO_URL = os.environ.get("DJANGO_INTERNAL_URL", "unix:///run/ai_app/ai_app.sock")
GUARD_TOKEN = os.environ.get("MCP_GUARD_INTERNAL_TOKEN", "")
DJANGO_HOST = os.environ.get("DJANGO_INTERNAL_HOST", "localhost")

OPEN_DOCUMENT_MESSAGE = (
    "Файл открыт в OnlyOffice; предложите правки в окне плагина "
    "или сохраните новый файл-черновик."
)
DELETE_DENIED_MESSAGE = "Удаление файлов через персональную консоль запрещено."
LOCK_CHECK_FAILED_MESSAGE = (
    "Не удалось проверить, открыт ли файл в OnlyOffice; запись отклонена."
)
FILE_ID_NOT_FOUND_MESSAGE = "Файл с этим id не найден в доступных папках Nextcloud."
PATH_ARGUMENT_KEYS = ("path", "source_path", "destination_path", "scope")
CREATE_PATH_TOOLS = frozenset(
    {"nc_webdav_create_directory", "nc_webdav_write_file", "nc_webdav_create_docx"}
)
DESTINATION_PATH_TOOLS = frozenset({"nc_webdav_move_resource", "nc_webdav_copy_resource"})
FILE_ID_REF = re.compile(
    r"^(?:https?://[^/\s]+)?/?(?:index\.php/)?f/(\d+)/?$"
    r"|^(\d+)$",
    re.IGNORECASE,
)

READ_TOOLS = frozenset(
    {
        "nc_webdav_list_directory",
        "nc_webdav_read_file",
        "nc_webdav_view_image",
        "nc_webdav_download_file",
        "nc_webdav_grep_file",
        "nc_webdav_list_comments",
        "nc_webdav_list_versions",
        "nc_webdav_read_version",
        "nc_webdav_diff_versions",
        "nc_webdav_search_files",
        "nc_webdav_find_by_name",
        "nc_webdav_find_by_type",
        "nc_webdav_list_favorites",
        "nc_webdav_find_by_tag_name",
        "nc_webdav_list_trash",
    }
)
DELETE_TOOLS = frozenset({"nc_webdav_delete_resource", "nc_webdav_restore_from_trash"})
MUTATING_TOOLS = frozenset(
    {
        "nc_webdav_write_file",
        "nc_webdav_edit_file",
        "nc_webdav_create_docx",
        "nc_webdav_append_docx",
        "nc_webdav_create_directory",
        "nc_webdav_delete_resource",
        "nc_webdav_move_resource",
        "nc_webdav_copy_resource",
        "nc_webdav_create_comment",
        "nc_webdav_restore_version",
        "nc_webdav_set_version_label",
        "nc_webdav_restore_from_trash",
    }
)


def tool_name_from_rpc(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    if payload.get("method") != "tools/call":
        return ""
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    return str(params.get("name") or "")


def tool_arguments_from_rpc(payload) -> dict:
    if not isinstance(payload, dict):
        return {}
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    arguments = params.get("arguments")
    return arguments if isinstance(arguments, dict) else {}


def tool_params_from_rpc(payload, name: str, arguments: dict) -> dict:
    params = {"name": name, "arguments": arguments}
    original = payload.get("params") if isinstance(payload, dict) else None
    meta = original.get("_meta") if isinstance(original, dict) else None
    if isinstance(meta, dict):
        params["_meta"] = meta
    return params


def is_read_tool(name: str) -> bool:
    return name in READ_TOOLS


def is_mutating_tool(name: str) -> bool:
    return name in MUTATING_TOOLS or name.startswith("nc_webdav_delete")


def rpc_method_from_payload(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("method") or "")


def send_json(handler: BaseHTTPRequestHandler, payload, status: int = 200) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def tool_call_result(content, *, is_error: bool, structured=None) -> dict:
    result = {
        "resultType": "complete",
        "content": content,
        "isError": is_error,
    }
    if structured is not None:
        result["structuredContent"] = structured
    return result


def blocked_rpc_response(request_id, message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": tool_call_result(
            [{"type": "text", "text": message}],
            is_error=True,
        ),
    }


class UnixHTTPConnection(HTTPConnection):
    def __init__(self, path: str, timeout: float = 5.0):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock


def django_request(method: str, path: str, payload: dict | None = None) -> dict:
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {
        "Host": DJANGO_HOST,
        "X-Forwarded-Proto": "https",
        "X-Mcp-Guard-Token": GUARD_TOKEN,
        "Accept": "application/json",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if DJANGO_URL.startswith("unix://"):
        conn = UnixHTTPConnection(DJANGO_URL[len("unix://") :], timeout=5.0)
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        if response.status >= 400:
            raise RuntimeError(f"django status {response.status}")
        return json.loads(raw.decode("utf-8") or "{}")
    request = Request(
        DJANGO_URL.rstrip("/") + path,
        data=body,
        headers=headers,
        method=method,
    )
    context = ssl._create_unverified_context() if DJANGO_URL.startswith("https://") else None
    with urlopen(request, timeout=5, context=context) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def evaluate_with_django(tool_name: str, arguments: dict, user_hint: str = "") -> dict:
    return django_request(
        "POST",
        "/_internal/nextcloud-mcp/evaluate/",
        {
            "tool_name": tool_name,
            "arguments": arguments,
            "username": user_hint,
            "record_audit": True,
        },
    )


def record_audit(tool_name: str, status: str, path: str, detail: str = "", user_hint: str = "") -> None:
    try:
        django_request(
            "POST",
            "/_internal/nextcloud-mcp/audit/",
            {
                "tool_name": tool_name,
                "status": status,
                "path": path,
                "detail": detail,
                "username": user_hint,
            },
        )
    except Exception:
        return


def decide_local(tool_name: str) -> dict | None:
    if tool_name in DELETE_TOOLS or tool_name.startswith("nc_webdav_delete"):
        return {
            "allowed": False,
            "status": "denied_policy",
            "message": DELETE_DENIED_MESSAGE,
        }
    if is_read_tool(tool_name) or not is_mutating_tool(tool_name):
        return {"allowed": True, "passthrough": True, "status": "allowed", "message": ""}
    return None


def inspect_rpc_for_guard(payload) -> dict | None:
    """Return a block decision, or None when the call should be proxied."""
    name = tool_name_from_rpc(payload)
    if not name:
        return None
    local = decide_local(name)
    if local is not None and not local.get("allowed", True):
        return local
    if local is not None and local.get("passthrough"):
        return None
    arguments = tool_arguments_from_rpc(payload)
    try:
        decision = evaluate_with_django(name, arguments)
    except Exception:
        return {
            "allowed": False,
            "status": "error",
            "message": LOCK_CHECK_FAILED_MESSAGE,
            "path": "",
        }
    if decision.get("allowed"):
        return None
    return decision


def _upstream_is_stream(handler: BaseHTTPRequestHandler, response) -> bool:
    content_type = (response.getheader("Content-Type") or "").lower()
    if "text/event-stream" in content_type:
        return True
    if handler.command == "GET":
        return True
    transfer = (response.getheader("Transfer-Encoding") or "").lower()
    return response.getheader("Content-Length") is None and "chunked" in transfer


def upstream_headers(handler: BaseHTTPRequestHandler, payload: dict) -> dict:
    headers = {}
    for key, value in handler.headers.items():
        lower = key.lower()
        if lower in {"host", "content-length", "mcp-method", "mcp-name"}:
            continue
        if lower.startswith("mcp-param-"):
            continue
        headers[key] = value
    headers["Content-Type"] = "application/json"
    headers["Accept"] = "application/json, text/event-stream"
    method = str(payload.get("method") or "")
    if method:
        headers["Mcp-Method"] = method
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    name = params.get("name") or params.get("uri")
    if name:
        headers["Mcp-Name"] = str(name)
    return headers


def file_id_from_ref(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = FILE_ID_REF.match(text)
    if not match:
        return ""
    return match.group(1) or match.group(2) or ""


def _listed_items(payload: dict) -> list:
    for key in ("results", "files"):
        items = payload.get(key)
        if isinstance(items, list):
            return items
    return []


def _path_for_file_id(items: list, file_id: str) -> str:
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("file_id") or "") == str(file_id) and item.get("path"):
            return str(item["path"])
    return ""


def resolve_file_id_path(handler: BaseHTTPRequestHandler, payload: dict, file_id: str) -> str:
    search_rpc = call_upstream_rpc(
        handler,
        {
            "jsonrpc": "2.0",
            "id": "guard-file-id-search",
            "method": "tools/call",
            "params": tool_params_from_rpc(
                payload,
                "nc_webdav_search_files",
                {"limit": 5000},
            ),
        },
    )
    try:
        found = _path_for_file_id(
            _listed_items(office_edit.tool_result_payload(search_rpc)),
            file_id,
        )
        if found:
            return found
    except Exception:
        pass
    pending = [""]
    seen = set()
    while pending:
        current = pending.pop(0)
        if current in seen:
            continue
        seen.add(current)
        list_rpc = call_upstream_rpc(
            handler,
            {
                "jsonrpc": "2.0",
                "id": "guard-file-id-list",
                "method": "tools/call",
                "params": tool_params_from_rpc(
                    payload,
                    "nc_webdav_list_directory",
                    {"path": current},
                ),
            },
        )
        listing = office_edit.tool_result_payload(list_rpc)
        items = _listed_items(listing)
        found = _path_for_file_id(items, file_id)
        if found:
            return found
        for item in items:
            if isinstance(item, dict) and item.get("is_directory") and item.get("path"):
                pending.append(str(item["path"]))
    raise ValueError(FILE_ID_NOT_FOUND_MESSAGE)


def _is_bare_file_id(value) -> bool:
    return str(value or "").strip().isdigit()


def should_resolve_file_id_argument(tool_name: str, key: str, value) -> bool:
    if not file_id_from_ref(value):
        return False
    if not _is_bare_file_id(value):
        return True
    if key == "destination_path":
        return False
    if tool_name in DESTINATION_PATH_TOOLS and key not in {"source_path", "path"}:
        return False
    if tool_name in CREATE_PATH_TOOLS:
        return False
    return True


def rewrite_file_id_arguments(handler: BaseHTTPRequestHandler, payload: dict) -> bool:
    tool_name = tool_name_from_rpc(payload)
    arguments = tool_arguments_from_rpc(payload)
    resolved = {}
    changed = False
    for key in PATH_ARGUMENT_KEYS:
        if key not in arguments:
            continue
        value = arguments.get(key)
        if not should_resolve_file_id_argument(tool_name, key, value):
            continue
        file_id = file_id_from_ref(value)
        if file_id not in resolved:
            resolved[file_id] = resolve_file_id_path(handler, payload, file_id)
        arguments[key] = resolved[file_id]
        changed = True
    return changed


def call_upstream_rpc(handler: BaseHTTPRequestHandler, payload: dict) -> dict:
    parsed = urlparse(UPSTREAM_URL)
    path = handler.path or "/mcp"
    body = json.dumps(payload).encode("utf-8")
    headers = upstream_headers(handler, payload)
    if parsed.scheme == "https":
        conn = HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=120)
    else:
        conn = HTTPConnection(parsed.hostname, parsed.port or 80, timeout=120)
    try:
        conn.request("POST", path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        return office_edit.parse_mcp_http_body(response.getheader("Content-Type") or "", raw)
    finally:
        conn.close()


def handle_docx_read(handler: BaseHTTPRequestHandler, payload: dict) -> None:
    arguments = tool_arguments_from_rpc(payload)
    path = str(arguments.get("path") or "")
    try:
        read_rpc = call_upstream_rpc(
            handler,
            {
                "jsonrpc": "2.0",
                "id": "guard-docx-read",
                "method": "tools/call",
                "params": tool_params_from_rpc(
                    payload,
                    "nc_webdav_read_file",
                    {"path": path, "parse_document": "raw"},
                ),
            },
        )
        raw_payload = office_edit.tool_result_payload(read_rpc)
        document, etag = office_edit.decode_raw_docx(raw_payload)
        text = office_edit.extract_docx_text(document)
        result = {
            "path": path,
            "etag": etag or raw_payload.get("etag"),
            "size": raw_payload.get("size") or len(document),
            "content": text,
            "content_format": "text",
            "parsed": True,
            "success": True,
        }
        send_json(
            handler,
            {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "result": tool_call_result(
                    [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    is_error=False,
                    structured=result,
                ),
            },
        )
    except Exception as exc:
        send_json(handler, blocked_rpc_response(payload.get("id"), str(exc)))


def _upstream_file_exists(handler: BaseHTTPRequestHandler, payload: dict, path: str) -> bool:
    try:
        read_rpc = call_upstream_rpc(
            handler,
            {
                "jsonrpc": "2.0",
                "id": "guard-docx-exists",
                "method": "tools/call",
                "params": tool_params_from_rpc(
                    payload,
                    "nc_webdav_read_file",
                    {"path": path, "parse_document": "raw"},
                ),
            },
        )
        office_edit.tool_result_payload(read_rpc)
        return True
    except Exception as exc:
        message = str(exc).lower()
        missing = (
            "not found",
            "does not exist",
            "no such file",
            "не найден",
            "не существует",
            "404",
        )
        if any(token in message for token in missing):
            return False
        raise


def _read_upstream_bytes(handler: BaseHTTPRequestHandler, payload: dict, path: str, request_id: str) -> tuple[bytes, str]:
    read_rpc = call_upstream_rpc(
        handler,
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": tool_params_from_rpc(
                payload,
                "nc_webdav_read_file",
                {"path": path, "parse_document": "raw"},
            ),
        },
    )
    return office_edit.decode_raw_docx(office_edit.tool_result_payload(read_rpc))


def _load_docx_images(handler: BaseHTTPRequestHandler, payload: dict, blocks: list[dict]) -> list[dict]:
    images = {}
    for image_path in office_create.image_paths(blocks):
        if image_path in images:
            continue
        data, _etag = _read_upstream_bytes(handler, payload, image_path, "guard-docx-image")
        if len(data) > office_create.MAX_IMAGE_BYTES:
            raise ValueError(f"image is larger than {office_create.MAX_IMAGE_BYTES} bytes")
        images[image_path] = (data, office_create.detect_image_ext(data, image_path))
    return office_create.attach_image_bytes(blocks, images)


def handle_docx_create(handler: BaseHTTPRequestHandler, payload: dict) -> None:
    arguments = tool_arguments_from_rpc(payload)
    path = str(arguments.get("path") or "")
    try:
        if not office_edit.is_docx_path(path):
            raise ValueError("path must end with .docx")
        blocks = office_create.blocks_from_arguments(arguments)
        blocks = _load_docx_images(handler, payload, blocks)
        document = office_create.build_docx(blocks)
        if _upstream_file_exists(handler, payload, path):
            raise ValueError("Файл уже существует; создайте документ под новым именем.")
        write_rpc = call_upstream_rpc(
            handler,
            {
                "jsonrpc": "2.0",
                "id": "guard-docx-create",
                "method": "tools/call",
                "params": tool_params_from_rpc(
                    payload,
                    "nc_webdav_write_file",
                    {
                        "path": path,
                        "content": office_edit.encode_docx(document),
                        "content_type": office_edit.DOCX_CONTENT_TYPE,
                    },
                ),
            },
        )
        written = office_edit.tool_result_payload(write_rpc)
        result = {
            "path": path,
            "etag": written.get("etag"),
            "size": written.get("size") or len(document),
            "blocks": len(blocks),
            "success": True,
        }
        record_audit("nc_webdav_create_docx", "allowed", path, "docx created")
        send_json(
            handler,
            {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "result": tool_call_result(
                    [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    is_error=False,
                    structured=result,
                ),
            },
        )
    except Exception as exc:
        record_audit("nc_webdav_create_docx", "error", path, str(exc))
        send_json(handler, blocked_rpc_response(payload.get("id"), str(exc)))


def handle_docx_append(handler: BaseHTTPRequestHandler, payload: dict) -> None:
    arguments = tool_arguments_from_rpc(payload)
    path = str(arguments.get("path") or "")
    if_match = arguments.get("if_match")
    try:
        if not office_edit.is_docx_path(path):
            raise ValueError("path must end with .docx")
        blocks = office_create.blocks_from_arguments(arguments)
        blocks = _load_docx_images(handler, payload, blocks)
        document, etag = _read_upstream_bytes(handler, payload, path, "guard-docx-append-read")
        if if_match and etag and str(if_match) not in {"*", etag}:
            raise ValueError("Файл изменился после чтения; прочитайте его снова.")
        updated = office_create.append_docx(document, blocks)
        write_rpc = call_upstream_rpc(
            handler,
            {
                "jsonrpc": "2.0",
                "id": "guard-docx-append-write",
                "method": "tools/call",
                "params": tool_params_from_rpc(
                    payload,
                    "nc_webdav_write_file",
                    {
                        "path": path,
                        "content": office_edit.encode_docx(updated),
                        "content_type": office_edit.DOCX_CONTENT_TYPE,
                        "if_match": etag or if_match or "*",
                    },
                ),
            },
        )
        written = office_edit.tool_result_payload(write_rpc)
        result = {
            "path": path,
            "etag": written.get("etag"),
            "size": written.get("size") or len(updated),
            "blocks": len(blocks),
            "success": True,
        }
        record_audit("nc_webdav_append_docx", "allowed", path, "docx appended")
        send_json(
            handler,
            {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "result": tool_call_result(
                    [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    is_error=False,
                    structured=result,
                ),
            },
        )
    except Exception as exc:
        record_audit("nc_webdav_append_docx", "error", path, str(exc))
        send_json(handler, blocked_rpc_response(payload.get("id"), str(exc)))


def handle_docx_edit(handler: BaseHTTPRequestHandler, payload: dict) -> None:
    arguments = tool_arguments_from_rpc(payload)
    path = str(arguments.get("path") or "")
    edits = arguments.get("edits") or []
    if_match = arguments.get("if_match")
    try:
        read_rpc = call_upstream_rpc(
            handler,
            {
                "jsonrpc": "2.0",
                "id": "guard-docx-read",
                "method": "tools/call",
                "params": tool_params_from_rpc(
                    payload,
                    "nc_webdav_read_file",
                    {"path": path, "parse_document": "raw"},
                ),
            },
        )
        document, etag = office_edit.decode_raw_docx(office_edit.tool_result_payload(read_rpc))
        if if_match and etag and str(if_match) not in {"*", etag}:
            raise ValueError("Файл изменился после чтения; прочитайте его снова.")
        updated, replacements = office_edit.apply_docx_edits(document, edits)
        write_rpc = call_upstream_rpc(
            handler,
            {
                "jsonrpc": "2.0",
                "id": "guard-docx-write",
                "method": "tools/call",
                "params": tool_params_from_rpc(
                    payload,
                    "nc_webdav_write_file",
                    {
                        "path": path,
                        "content": office_edit.encode_docx(updated),
                        "content_type": office_edit.DOCX_CONTENT_TYPE,
                        "if_match": etag or if_match or "*",
                    },
                ),
            },
        )
        written = office_edit.tool_result_payload(write_rpc)
        result = {
            "path": path,
            "etag": written.get("etag"),
            "size": written.get("size") or len(updated),
            "replacements": replacements,
            "edits_applied": len(edits) if isinstance(edits, list) else 0,
            "success": True,
            "diff": "",
            "diff_truncated": False,
        }
        record_audit("nc_webdav_edit_file", "allowed", path, "docx text edit")
        send_json(
            handler,
            {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "result": tool_call_result(
                    [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    is_error=False,
                    structured=result,
                ),
            },
        )
    except Exception as exc:
        record_audit("nc_webdav_edit_file", "error", path, str(exc))
        send_json(handler, blocked_rpc_response(payload.get("id"), str(exc)))


def proxy_tools_list(handler: BaseHTTPRequestHandler, body: bytes) -> None:
    parsed = urlparse(UPSTREAM_URL)
    path = handler.path or "/mcp"
    headers = {
        key: value
        for key, value in handler.headers.items()
        if key.lower() not in {"host", "content-length"}
    }
    if parsed.scheme == "https":
        conn = HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=120)
    else:
        conn = HTTPConnection(parsed.hostname, parsed.port or 80, timeout=120)
    try:
        conn.request("POST", path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        content_type = response.getheader("Content-Type") or "application/json"
        try:
            rpc = office_edit.parse_mcp_http_body(content_type, raw)
            raw = office_edit.encode_mcp_http_body(
                content_type, office_edit.rewrite_tools_list(rpc)
            )
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            pass
        handler.send_response(response.status)
        hop = {"transfer-encoding", "connection", "keep-alive", "content-length"}
        for key, value in response.getheaders():
            if key.lower() in hop:
                continue
            handler.send_header(key, value)
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)
    finally:
        conn.close()


def proxy_upstream(handler: BaseHTTPRequestHandler, body: bytes) -> None:
    parsed = urlparse(UPSTREAM_URL)
    path = handler.path or "/mcp"
    headers = {
        key: value
        for key, value in handler.headers.items()
        if key.lower() not in {"host", "content-length"}
    }
    if parsed.scheme == "https":
        conn = HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=120)
    else:
        conn = HTTPConnection(parsed.hostname, parsed.port or 80, timeout=120)
    conn.request(handler.command, path, body=body, headers=headers)
    response = conn.getresponse()
    streaming = _upstream_is_stream(handler, response)
    if streaming and getattr(conn, "sock", None) is not None:
        try:
            conn.sock.settimeout(None)
        except OSError:
            pass
    handler.send_response(response.status)
    # BaseHTTPRequestHandler adds its own Content-Length on buffered
    # replies. Forwarding the upstream value makes nginx reject POST /mcp.
    hop = {"transfer-encoding", "connection", "keep-alive", "content-length"}
    for key, value in response.getheaders():
        if key.lower() in hop:
            continue
        handler.send_header(key, value)
    if streaming:
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("X-Accel-Buffering", "no")
        handler.send_header("Connection", "close")
        handler.close_connection = True
        handler.end_headers()
        try:
            read_chunk = getattr(response, "read1", response.read)
            while True:
                chunk = read_chunk(8192)
                if not chunk:
                    break
                handler.wfile.write(chunk)
                handler.wfile.flush()
        finally:
            conn.close()
        return
    payload = response.read()
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)
    conn.close()


class GuardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path.split("?", 1)[0] in {"/health", "/healthz"}:
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        proxy_upstream(self, b"")

    def do_DELETE(self):
        proxy_upstream(self, b"")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        payload = None
        if body:
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
        if isinstance(payload, dict) and tool_name_from_rpc(payload):
            try:
                if rewrite_file_id_arguments(self, payload):
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            except Exception as exc:
                send_json(self, blocked_rpc_response(payload.get("id"), str(exc)))
                return
        decision = inspect_rpc_for_guard(payload) if payload is not None else None
        if decision is not None:
            name = tool_name_from_rpc(payload)
            if decision.get("status") == "denied_policy":
                record_audit(name, "denied_policy", str(decision.get("path") or ""), decision.get("message") or "")
            elif decision.get("status") == "error":
                record_audit(name, "error", str(decision.get("path") or ""), "lock check failed")
            response = blocked_rpc_response(payload.get("id") if isinstance(payload, dict) else None, decision.get("message") or OPEN_DOCUMENT_MESSAGE)
            send_json(self, response)
            return
        if rpc_method_from_payload(payload) == "tools/list":
            proxy_tools_list(self, body)
            return
        arguments = tool_arguments_from_rpc(payload) if payload is not None else {}
        tool_name = tool_name_from_rpc(payload)
        path = str(arguments.get("path") or "")
        if tool_name == "nc_webdav_read_file" and office_edit.is_docx_path(path):
            if str(arguments.get("parse_document") or "auto") != "raw":
                handle_docx_read(self, payload)
                return
        if tool_name == "nc_webdav_edit_file" and office_edit.is_docx_path(path):
            handle_docx_edit(self, payload)
            return
        if tool_name == "nc_webdav_create_docx":
            handle_docx_create(self, payload)
            return
        if tool_name == "nc_webdav_append_docx":
            handle_docx_append(self, payload)
            return
        if tool_name == "nc_webdav_write_file" and office_edit.is_docx_path(path):
            record_audit(tool_name, "denied_policy", path, office_edit.DOCX_WRITE_DENIED_MESSAGE)
            send_json(self, blocked_rpc_response(payload.get("id"), office_edit.DOCX_WRITE_DENIED_MESSAGE))
            return
        proxy_upstream(self, body)


def serve() -> None:
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), GuardHandler)
    server.serve_forever()


if __name__ == "__main__":
    serve()
