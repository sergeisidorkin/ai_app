"""Edit Word text through the existing Nextcloud MCP write tools.

Upstream nc_webdav_edit_file refuses Office files. The personal console
has no shell or Code Mode, so the guard applies the same text replacements
to .docx contents and writes the document back with the caller's token.
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = "{%s}" % W_NS
DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document;base64"
)
EDIT_FILE_DESCRIPTION = (
    "Change part of an existing file in place by exact text replacement. "
    "Works for plain UTF-8 text files and for .docx Word documents. "
    "Send only the passage to replace and its replacement, not the whole file. "
    "Each edit replaces old_string with new_string. old_string must match the "
    "current visible document text exactly and must occur once unless replace_all is true. "
    "For .docx, use the extracted paragraph text, not XML and not the file name. "
    "Pass if_match from an earlier nc_webdav_read_file when you have the etag. "
    "PDFs, spreadsheets, images, audio, video and archives are refused. "
    "path may be a Nextcloud path, a numeric file id, or a /f/<id> link."
)
READ_FILE_DESCRIPTION = (
    "Read a file from Nextcloud. path may be a Nextcloud path, a numeric "
    "file id, or a /f/<id> share link. For .docx Word documents the default "
    "reply is the visible paragraph text, plus the etag for a later edit. "
    "Use parse_document=raw only when the raw file bytes are required."
)
WRITE_FILE_DESCRIPTION = (
    "Write a plain text or binary file in Nextcloud. Do not use this tool "
    "to create or overwrite a .docx Word document. Create a new .docx with "
    "nc_webdav_create_docx, append to a closed .docx with nc_webdav_append_docx, "
    "and change existing text with nc_webdav_edit_file."
)
DOCX_WRITE_DENIED_MESSAGE = (
    "Нельзя записывать .docx через nc_webdav_write_file. "
    "Новый документ создайте через nc_webdav_create_docx, "
    "допишите закрытый файл через nc_webdav_append_docx, "
    "существующий текст измените через nc_webdav_edit_file."
)

ElementTree.register_namespace("w", W_NS)


def is_docx_path(path: str) -> bool:
    return str(path or "").strip().lower().endswith(".docx")


def parse_mcp_http_body(content_type: str, body: bytes):
    text = body.decode("utf-8")
    if "text/event-stream" in (content_type or "").lower():
        payload = None
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = json.loads(line[5:].strip())
        if payload is None:
            raise ValueError("empty MCP event stream")
        return payload
    return json.loads(text)


def encode_mcp_http_body(content_type: str, payload) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False)
    if "text/event-stream" in (content_type or "").lower():
        return f"event: message\ndata: {raw}\n\n".encode("utf-8")
    return raw.encode("utf-8")


def tool_result_payload(rpc) -> dict:
    if not isinstance(rpc, dict):
        raise ValueError("MCP reply is not an object")
    if rpc.get("error"):
        message = rpc["error"]
        if isinstance(message, dict):
            message = message.get("message") or message
        raise ValueError(str(message))
    result = rpc.get("result")
    if not isinstance(result, dict):
        raise ValueError("MCP reply has no result")
    if result.get("isError"):
        texts = [
            str(item.get("text") or "")
            for item in result.get("content") or []
            if isinstance(item, dict)
        ]
        raise ValueError(" ".join(texts).strip() or "MCP tool failed")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for item in result.get("content") or []:
        if not isinstance(item, dict) or item.get("type") != "text":
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("MCP tool reply has no structured content")


def rewrite_tools_list(rpc):
    if not isinstance(rpc, dict):
        return rpc
    result = rpc.get("result")
    if not isinstance(result, dict):
        return rpc
    tools = result.get("tools")
    if not isinstance(tools, list):
        return rpc
    names = set()
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        names.add(tool.get("name"))
        if tool.get("name") == "nc_webdav_edit_file":
            tool["description"] = EDIT_FILE_DESCRIPTION
        elif tool.get("name") == "nc_webdav_read_file":
            tool["description"] = READ_FILE_DESCRIPTION
        elif tool.get("name") == "nc_webdav_write_file":
            tool["description"] = WRITE_FILE_DESCRIPTION
    if "nc_webdav_create_docx" not in names:
        tools.append(dict(_create_module().CREATE_DOCX_TOOL))
    if "nc_webdav_append_docx" not in names:
        tools.append(dict(_create_module().APPEND_DOCX_TOOL))
    return rpc


def _create_module():
    module = sys.modules.get("office_create")
    if module is None:
        path = Path(__file__).resolve().parent / "office_create.py"
        spec = importlib.util.spec_from_file_location("office_create", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


def _paragraph_text(paragraph) -> str:
    return "".join(node.text or "" for node in paragraph.iter(W + "t"))


def _set_paragraph_text(paragraph, text: str) -> None:
    nodes = list(paragraph.iter(W + "t"))
    if not nodes:
        run = ElementTree.SubElement(paragraph, W + "r")
        node = ElementTree.SubElement(run, W + "t")
        node.text = text
        return
    nodes[0].text = text
    if text[:1].isspace() or text[-1:].isspace():
        nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for node in nodes[1:]:
        node.text = ""


def _document_paragraphs(root):
    return list(root.iter(W + "p"))


def _replace_in_document(root, old: str, new: str, replace_all: bool) -> int:
    if old == "":
        raise ValueError("old_string must not be empty")
    paragraphs = _document_paragraphs(root)
    joined = "\n".join(_paragraph_text(item) for item in paragraphs)
    count = joined.count(old)
    if count == 0:
        raise ValueError(f"old_string was not found: {old}")
    if count > 1 and not replace_all:
        raise ValueError("old_string matched more than once")
    remaining = count if replace_all else 1
    if "\n" not in old:
        for paragraph in paragraphs:
            text = _paragraph_text(paragraph)
            found = text.count(old)
            if not found:
                continue
            if replace_all:
                _set_paragraph_text(paragraph, text.replace(old, new))
                remaining -= found
            else:
                _set_paragraph_text(paragraph, text.replace(old, new, 1))
                remaining -= 1
            if remaining <= 0:
                break
        return count if replace_all else 1
    updated = joined.replace(old, new) if replace_all else joined.replace(old, new, 1)
    new_parts = updated.split("\n")
    if len(new_parts) != len(paragraphs):
        # Keep the original paragraph count when the replacement changes lines:
        # put the whole new text into the first paragraph and clear the rest
        # only when the match spanned the entire document.
        if old == joined:
            _set_paragraph_text(paragraphs[0], updated)
            for paragraph in paragraphs[1:]:
                _set_paragraph_text(paragraph, "")
            return 1
        raise ValueError("multiline edit must stay inside the matched paragraphs")
    for paragraph, text in zip(paragraphs, new_parts):
        if _paragraph_text(paragraph) != text:
            _set_paragraph_text(paragraph, text)
    return count if replace_all else 1


def apply_docx_edits(document: bytes, edits: list) -> tuple[bytes, int]:
    if not isinstance(edits, list) or not edits:
        raise ValueError("edits must be a non-empty list")
    source = zipfile.ZipFile(io.BytesIO(document))
    try:
        xml = source.read("word/document.xml")
    except KeyError as exc:
        raise ValueError("docx is missing word/document.xml") from exc
    root = ElementTree.fromstring(xml)
    replacements = 0
    for index, edit in enumerate(edits, start=1):
        if not isinstance(edit, dict):
            raise ValueError(f"edit {index} is not an object")
        old = str(edit.get("old_string") or "")
        new = str(edit.get("new_string") if edit.get("new_string") is not None else "")
        replace_all = bool(edit.get("replace_all"))
        try:
            replacements += _replace_in_document(root, old, new, replace_all)
        except ValueError as exc:
            raise ValueError(f"edit {index}: {exc}") from exc
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "word/document.xml":
                data = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
            target.writestr(info, data)
    source.close()
    return output.getvalue(), replacements


def decode_raw_docx(read_payload: dict) -> tuple[bytes, str]:
    content = read_payload.get("content")
    if not isinstance(content, str) or not content:
        raise ValueError("raw docx read returned no content")
    encoding = str(read_payload.get("content_format") or read_payload.get("encoding") or "")
    if encoding and encoding != "base64":
        raw = content.encode("utf-8")
    else:
        raw = base64.b64decode(content)
    etag = str(read_payload.get("etag") or "")
    return raw, etag


def encode_docx(document: bytes) -> str:
    return base64.b64encode(document).decode("ascii")


def extract_docx_text(document: bytes) -> str:
    source = zipfile.ZipFile(io.BytesIO(document))
    try:
        xml = source.read("word/document.xml")
    except KeyError as exc:
        raise ValueError("docx is missing word/document.xml") from exc
    root = ElementTree.fromstring(xml)
    source.close()
    return "\n".join(_paragraph_text(item) for item in _document_paragraphs(root))
