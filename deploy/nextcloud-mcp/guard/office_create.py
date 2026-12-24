"""Build a .docx from a small document structure.

The personal console must not assemble ZIP, XML or base64. The guard
turns paragraphs, headings and tables into a Word file and writes it
with the caller's Nextcloud token.
"""

from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = "{%s}" % W_NS
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

MAX_BLOCKS = 400
MAX_TEXT = 20000
MAX_TOTAL_CHARS = 200000
MAX_TABLE_ROWS = 80
MAX_TABLE_COLS = 16

CREATE_DOCX_TOOL = {
    "name": "nc_webdav_create_docx",
    "description": (
        "Create a new .docx Word document from visible text. "
        "Pass path ending in .docx and either text or blocks. "
        "text is plain text: each line becomes a paragraph. "
        "blocks is a list of paragraph, heading or table items. "
        "A heading uses level 1, 2 or 3. A table uses rows, each row a list of cell strings. "
        "Do not send ZIP, XML or base64. The file must not already exist. "
        "path may be a Nextcloud path. Pictures and charts are not accepted yet."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Nextcloud path of the new .docx file.",
            },
            "text": {
                "type": "string",
                "description": "Plain document text. Each line becomes a paragraph.",
            },
            "blocks": {
                "type": "array",
                "description": "Document blocks: paragraph, heading or table.",
                "items": {"type": "object"},
            },
        },
        "required": ["path"],
    },
}

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""

ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""

DOCUMENT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>
"""

STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:sz w:val="24"/></w:rPr></w:style>
</w:styles>
"""

ElementTree.register_namespace("w", W_NS)


def blocks_from_arguments(arguments: dict) -> list[dict]:
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    blocks = arguments.get("blocks")
    text = arguments.get("text")
    if blocks and text not in (None, ""):
        raise ValueError("pass either text or blocks, not both")
    if isinstance(blocks, list) and blocks:
        return [_normalize_block(item, index) for index, item in enumerate(blocks, start=1)]
    if isinstance(text, str):
        lines = text.splitlines() or [text]
        if text == "":
            raise ValueError("text must not be empty")
        return [{"type": "paragraph", "text": line} for line in lines]
    raise ValueError("pass text or a non-empty blocks list")


def build_docx(blocks: list[dict]) -> bytes:
    if not blocks:
        raise ValueError("document has no content")
    if len(blocks) > MAX_BLOCKS:
        raise ValueError(f"document has more than {MAX_BLOCKS} blocks")
    total = 0
    body = ElementTree.Element(W + "body")
    for block in blocks:
        kind = block["type"]
        if kind == "table":
            body.append(_table(block["rows"]))
            total += sum(len(cell) for row in block["rows"] for cell in row)
        else:
            body.append(_paragraph(block.get("text") or "", block.get("style")))
            total += len(block.get("text") or "")
        if total > MAX_TOTAL_CHARS:
            raise ValueError(f"document text is longer than {MAX_TOTAL_CHARS} characters")
    sect = ElementTree.SubElement(body, W + "sectPr")
    ElementTree.SubElement(sect, W + "pgSz", {W + "w": "11906", W + "h": "16838"})
    document = ElementTree.Element(W + "document")
    document.append(body)
    xml = ElementTree.tostring(document, encoding="utf-8", xml_declaration=True)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES)
        archive.writestr("_rels/.rels", ROOT_RELS)
        archive.writestr("word/document.xml", xml)
        archive.writestr("word/_rels/document.xml.rels", DOCUMENT_RELS)
        archive.writestr("word/styles.xml", STYLES)
    return output.getvalue()


def _normalize_block(item, index: int) -> dict:
    if not isinstance(item, dict):
        raise ValueError(f"block {index} is not an object")
    kind = str(item.get("type") or "paragraph").strip().lower()
    if kind == "paragraph":
        return {"type": "paragraph", "text": _clip_text(item.get("text"), f"block {index}")}
    if kind == "heading":
        level = item.get("level", 1)
        try:
            level = int(level)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"block {index} heading level must be 1, 2 or 3") from exc
        if level not in {1, 2, 3}:
            raise ValueError(f"block {index} heading level must be 1, 2 or 3")
        return {
            "type": "heading",
            "text": _clip_text(item.get("text"), f"block {index}"),
            "style": f"Heading{level}",
        }
    if kind == "table":
        rows = item.get("rows")
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"block {index} table needs rows")
        if len(rows) > MAX_TABLE_ROWS:
            raise ValueError(f"block {index} table has more than {MAX_TABLE_ROWS} rows")
        normalized = []
        width = None
        for row_index, row in enumerate(rows, start=1):
            if not isinstance(row, list) or not row:
                raise ValueError(f"block {index} row {row_index} must be a non-empty list")
            if len(row) > MAX_TABLE_COLS:
                raise ValueError(f"block {index} table has more than {MAX_TABLE_COLS} columns")
            if width is None:
                width = len(row)
            elif len(row) != width:
                raise ValueError(f"block {index} table rows must have the same length")
            normalized.append([_clip_text(cell, f"block {index} cell") for cell in row])
        return {"type": "table", "rows": normalized}
    raise ValueError(f"block {index} type must be paragraph, heading or table")


def _clip_text(value, label: str) -> str:
    text = "" if value is None else str(value)
    if len(text) > MAX_TEXT:
        raise ValueError(f"{label} text is longer than {MAX_TEXT} characters")
    return text


def _paragraph(text: str, style: str | None = None):
    paragraph = ElementTree.Element(W + "p")
    if style:
        props = ElementTree.SubElement(paragraph, W + "pPr")
        ElementTree.SubElement(props, W + "pStyle", {W + "val": style})
    run = ElementTree.SubElement(paragraph, W + "r")
    node = ElementTree.SubElement(run, W + "t")
    if text[:1].isspace() or text[-1:].isspace():
        node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    node.text = text
    return paragraph


def _table(rows: list[list[str]]):
    table = ElementTree.Element(W + "tbl")
    props = ElementTree.SubElement(table, W + "tblPr")
    ElementTree.SubElement(props, W + "tblW", {W + "w": "0", W + "type": "auto"})
    borders = ElementTree.SubElement(props, W + "tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        ElementTree.SubElement(
            borders,
            W + edge,
            {W + "val": "single", W + "sz": "4", W + "space": "0", W + "color": "000000"},
        )
    grid = ElementTree.SubElement(table, W + "tblGrid")
    for _ in rows[0]:
        ElementTree.SubElement(grid, W + "gridCol", {W + "w": "2000"})
    for row in rows:
        tr = ElementTree.SubElement(table, W + "tr")
        for cell in row:
            tc = ElementTree.SubElement(tr, W + "tc")
            tc.append(_paragraph(cell))
    return table
