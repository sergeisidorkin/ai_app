"""Build a .docx from a small document structure.

The personal console must not assemble ZIP, XML or base64. The guard
turns paragraphs, headings, tables, pictures and charts into a Word file
and writes it with the caller's Nextcloud token.
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
W = "{%s}" % W_NS
R = "{%s}" % R_NS

MAX_BLOCKS = 400
MAX_TEXT = 20000
MAX_TOTAL_CHARS = 200000
MAX_TABLE_ROWS = 80
MAX_TABLE_COLS = 16
MAX_IMAGES = 20
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_CHART_POINTS = 40
EMU_PER_CM = 360000
IMAGE_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
}
CHART_TYPES = {"bar", "line", "pie"}

CREATE_DOCX_TOOL = {
    "name": "nc_webdav_create_docx",
    "description": (
        "Create a new .docx Word document from visible content. "
        "Pass path ending in .docx and either text or blocks. "
        "text is plain text: each line becomes a paragraph. "
        "blocks may be paragraph, heading, table, image or chart. "
        "A heading uses level 1, 2 or 3. A table uses rows of cell strings. "
        "An image uses path of a PNG, JPEG or GIF already stored in Nextcloud. "
        "A chart uses chart bar, line or pie, plus categories and series values. "
        "Do not send ZIP, XML, base64 or an internet image URL. "
        "The file must not already exist. path may be a Nextcloud path."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Nextcloud path of the new .docx file."},
            "text": {"type": "string", "description": "Plain document text. Each line becomes a paragraph."},
            "blocks": {"type": "array", "description": "Document blocks.", "items": {"type": "object"}},
        },
        "required": ["path"],
    },
}

APPEND_DOCX_TOOL = {
    "name": "nc_webdav_append_docx",
    "description": (
        "Append content to the end of an existing closed .docx Word document. "
        "Pass path and either text or blocks, with the same block types as nc_webdav_create_docx. "
        "Do not use this on a file open in OnlyOffice. Do not send ZIP, XML or base64."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Nextcloud path of the existing .docx file."},
            "text": {"type": "string", "description": "Plain text to append. Each line becomes a paragraph."},
            "blocks": {"type": "array", "description": "Document blocks to append.", "items": {"type": "object"}},
            "if_match": {"type": "string", "description": "etag from an earlier read, if known."},
        },
        "required": ["path"],
    },
}

STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/><w:pPr><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:sz w:val="24"/></w:rPr></w:style>
</w:styles>
"""

for prefix, uri in (
    ("w", W_NS),
    ("r", R_NS),
    ("wp", WP_NS),
    ("a", A_NS),
    ("pic", PIC_NS),
    ("c", C_NS),
):
    ElementTree.register_namespace(prefix, uri)


def blocks_from_arguments(arguments: dict) -> list[dict]:
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    blocks = arguments.get("blocks")
    text = arguments.get("text")
    if blocks and text not in (None, ""):
        raise ValueError("pass either text or blocks, not both")
    if isinstance(blocks, list) and blocks:
        normalized = [_normalize_block(item, index) for index, item in enumerate(blocks, start=1)]
    elif isinstance(text, str):
        if text == "":
            raise ValueError("text must not be empty")
        lines = text.splitlines() or [text]
        normalized = [{"type": "paragraph", "text": line} for line in lines]
    else:
        raise ValueError("pass text or a non-empty blocks list")
    images = [block for block in normalized if block["type"] == "image"]
    if len(images) > MAX_IMAGES:
        raise ValueError(f"document has more than {MAX_IMAGES} images")
    return normalized


def image_paths(blocks: list[dict]) -> list[str]:
    return [block["path"] for block in blocks if block["type"] == "image"]


def detect_image_ext(data: bytes, path: str) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "gif"
    raise ValueError(f"image is not a PNG, JPEG or GIF: {path}")


def attach_image_bytes(blocks: list[dict], images: dict[str, tuple[bytes, str]]) -> list[dict]:
    attached = []
    for block in blocks:
        if block["type"] != "image":
            attached.append(block)
            continue
        payload = images.get(block["path"])
        if payload is None:
            raise ValueError(f"image was not loaded: {block['path']}")
        data, ext = payload
        item = dict(block)
        item["data"] = data
        item["ext"] = ext
        attached.append(item)
    return attached


def build_docx(blocks: list[dict]) -> bytes:
    package = _new_package()
    _append_blocks(package, blocks)
    return _package_bytes(package)


def append_docx(document: bytes, blocks: list[dict]) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(document))
    try:
        xml = source.read("word/document.xml").decode("utf-8")
    except KeyError as exc:
        source.close()
        raise ValueError("docx is missing word/document.xml") from exc
    parts = {name: source.read(name) for name in source.namelist() if not name.endswith("/")}
    source.close()
    rels_name = "word/_rels/document.xml.rels"
    rels_xml = parts.get(rels_name, b"").decode("utf-8")
    original_rels = _parse_relationships(rels_xml)
    package = {
        "parts": parts,
        "rels": list(original_rels),
        "defaults": {},
        "overrides": {},
        "next_rid": _next_relationship_id(original_rels),
        "next_docpr": _next_docpr_from_xml(xml),
    }
    if "word/styles.xml" not in parts:
        parts["word/styles.xml"] = STYLES.encode("utf-8")
        package["overrides"]["/word/styles.xml"] = (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"
        )
        if not any(item["target"] == "styles.xml" for item in package["rels"]):
            package["rels"].append(
                {
                    "id": f"rId{package['next_rid']}",
                    "type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles",
                    "target": "styles.xml",
                }
            )
            package["next_rid"] += 1
    fragments = _block_fragments(package, blocks)
    xml = _ensure_document_namespaces(xml, fragments)
    xml = _insert_document_fragments(xml, fragments)
    new_rels = package["rels"][len(original_rels) :]
    if new_rels:
        rels_xml = _append_relationships_xml(rels_xml, new_rels)
        parts[rels_name] = rels_xml.encode("utf-8")
    content_types = parts.get("[Content_Types].xml", b"").decode("utf-8")
    if content_types:
        content_types = _ensure_content_types(content_types, package)
        parts["[Content_Types].xml"] = content_types.encode("utf-8")
    parts["word/document.xml"] = xml.encode("utf-8")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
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
    if kind == "image":
        path = str(item.get("path") or "").strip()
        if not path:
            raise ValueError(f"block {index} image needs a Nextcloud path")
        lowered = path.lower()
        if lowered.startswith("http://") or lowered.startswith("https://") or lowered.startswith("data:"):
            raise ValueError(f"block {index} image path must be a Nextcloud file, not a URL")
        ext = lowered.rsplit(".", 1)[-1] if "." in lowered else ""
        if ext not in IMAGE_TYPES:
            raise ValueError(f"block {index} image must be PNG, JPEG or GIF")
        return {
            "type": "image",
            "path": path,
            "width_cm": _positive_cm(item.get("width_cm"), 12.0, f"block {index} width_cm"),
            "height_cm": _positive_cm(item.get("height_cm"), 8.0, f"block {index} height_cm"),
            "caption": _clip_text(item.get("caption") or "", f"block {index} caption"),
        }
    if kind == "chart":
        chart = str(item.get("chart") or item.get("chart_type") or "bar").strip().lower()
        if chart not in CHART_TYPES:
            raise ValueError(f"block {index} chart must be bar, line or pie")
        categories = item.get("categories") or []
        series = item.get("series") or []
        if not isinstance(categories, list) or not categories:
            raise ValueError(f"block {index} chart needs categories")
        if not isinstance(series, list) or not series:
            raise ValueError(f"block {index} chart needs series")
        if len(categories) > MAX_CHART_POINTS:
            raise ValueError(f"block {index} chart has more than {MAX_CHART_POINTS} categories")
        labels = [_clip_text(value, f"block {index} category") for value in categories]
        parsed_series = []
        for series_index, entry in enumerate(series, start=1):
            if not isinstance(entry, dict):
                raise ValueError(f"block {index} series {series_index} is not an object")
            values = entry.get("values")
            if not isinstance(values, list) or len(values) != len(labels):
                raise ValueError(f"block {index} series {series_index} values must match categories")
            numbers = []
            for value in values:
                try:
                    numbers.append(float(value))
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"block {index} series {series_index} values must be numbers") from exc
            parsed_series.append(
                {
                    "name": _clip_text(entry.get("name") or f"Series {series_index}", f"block {index} series"),
                    "values": numbers,
                }
            )
        if chart == "pie" and len(parsed_series) != 1:
            raise ValueError(f"block {index} pie chart needs exactly one series")
        return {
            "type": "chart",
            "chart": chart,
            "categories": labels,
            "series": parsed_series,
            "width_cm": _positive_cm(item.get("width_cm"), 14.0, f"block {index} width_cm"),
            "height_cm": _positive_cm(item.get("height_cm"), 8.0, f"block {index} height_cm"),
            "caption": _clip_text(item.get("caption") or "", f"block {index} caption"),
        }
    raise ValueError(f"block {index} type must be paragraph, heading, table, image or chart")


def _clip_text(value, label: str) -> str:
    text = "" if value is None else str(value)
    if len(text) > MAX_TEXT:
        raise ValueError(f"{label} text is longer than {MAX_TEXT} characters")
    return text


def _positive_cm(value, default: float, label: str) -> float:
    if value in (None, ""):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    if number <= 0 or number > 20:
        raise ValueError(f"{label} must be between 0 and 20")
    return number


def _new_package() -> dict:
    document = ElementTree.Element(W + "document")
    body = ElementTree.SubElement(document, W + "body")
    sect = ElementTree.SubElement(body, W + "sectPr")
    ElementTree.SubElement(sect, W + "pgSz", {W + "w": "11906", W + "h": "16838"})
    return {
        "document": document,
        "rels": [
            {
                "id": "rId1",
                "type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles",
                "target": "styles.xml",
            }
        ],
        "parts": {
            "word/styles.xml": STYLES.encode("utf-8"),
        },
        "defaults": {"rels": "application/vnd.openxmlformats-package.relationships+xml", "xml": "application/xml"},
        "overrides": {
            "/word/document.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
            "/word/styles.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml",
        },
        "next_rid": 2,
        "next_docpr": 1,
        "root_rels": [
            {
                "id": "rId1",
                "type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
                "target": "word/document.xml",
            }
        ],
    }


def _append_blocks(package: dict, blocks: list[dict]) -> None:
    body = package["document"].find(W + "body")
    if body is None:
        raise ValueError("docx is missing document body")
    sect = body.find(W + "sectPr")
    insert_at = list(body).index(sect) if sect is not None else len(list(body))
    for element in _block_elements(package, blocks):
        body.insert(insert_at, element)
        insert_at += 1


def _block_elements(package: dict, blocks: list[dict]) -> list:
    if not blocks:
        raise ValueError("document has no content")
    if len(blocks) > MAX_BLOCKS:
        raise ValueError(f"document has more than {MAX_BLOCKS} blocks")
    elements = []
    total = 0
    for block in blocks:
        kind = block["type"]
        if kind == "table":
            element = _table(block["rows"])
            total += sum(len(cell) for row in block["rows"] for cell in row)
        elif kind == "image":
            element = _image_paragraph(package, block)
        elif kind == "chart":
            element = _chart_paragraph(package, block)
        else:
            element = _paragraph(block.get("text") or "", block.get("style"))
            total += len(block.get("text") or "")
        if total > MAX_TOTAL_CHARS:
            raise ValueError(f"document text is longer than {MAX_TOTAL_CHARS} characters")
        elements.append(element)
        caption = block.get("caption") or ""
        if caption:
            elements.append(_paragraph(caption))
    return elements


def _block_fragments(package: dict, blocks: list[dict]) -> list[str]:
    return [ElementTree.tostring(element, encoding="unicode") for element in _block_elements(package, blocks)]


def _parse_relationships(rels_xml: str) -> list[dict]:
    if not rels_xml.strip():
        return []
    root = ElementTree.fromstring(rels_xml.encode("utf-8"))
    rels = []
    for rel in root:
        item = {"id": rel.get("Id") or "", "type": rel.get("Type") or "", "target": rel.get("Target") or ""}
        target_mode = rel.get("TargetMode")
        if target_mode:
            item["target_mode"] = target_mode
        rels.append(item)
    return rels


def _next_relationship_id(rels: list[dict]) -> int:
    next_rid = 1
    for rel in rels:
        rid = rel.get("id") or ""
        if rid.startswith("rId"):
            try:
                next_rid = max(next_rid, int(rid[3:]) + 1)
            except ValueError:
                continue
    return next_rid


def _next_docpr_from_xml(xml: str) -> int:
    highest = 0
    for match in re.finditer(r'\b(?:wp:)?docPr\b[^>]*\bid="(\d+)"', xml):
        highest = max(highest, int(match.group(1)))
    return highest + 1


def _ensure_document_namespaces(xml: str, fragments: list[str]) -> str:
    blob = "".join(fragments)
    needed = {
        "w": W_NS,
        "r": R_NS,
        "wp": WP_NS,
        "a": A_NS,
        "pic": PIC_NS,
        "c": C_NS,
    }
    match = re.search(r"<[^!?/][^>]*document\b[^>]*>", xml)
    if match is None:
        raise ValueError("docx is missing document root")
    start = match.group(0)
    updated = start
    for prefix, uri in needed.items():
        if f"<{prefix}:" not in blob and f" {prefix}:" not in blob and f"</{prefix}:" not in blob:
            continue
        if f"xmlns:{prefix}=" in updated:
            continue
        updated = updated[:-1] + f' xmlns:{prefix}="{uri}">'
    if updated == start:
        return xml
    return xml[: match.start()] + updated + xml[match.end() :]


def _insert_document_fragments(xml: str, fragments: list[str]) -> str:
    close = xml.rfind("</w:body>")
    if close < 0:
        raise ValueError("docx is missing document body")
    before = xml[:close]
    stripped = before.rstrip()
    insert_at = close
    if stripped.endswith("</w:sectPr>"):
        start = stripped.rfind("<w:sectPr")
        if start >= 0:
            insert_at = start
    else:
        self_closing = re.search(r"<w:sectPr\b[^>]*/>\s*$", stripped)
        if self_closing:
            insert_at = self_closing.start()
    return xml[:insert_at] + "".join(fragments) + xml[insert_at:]


def _append_relationships_xml(rels_xml: str, rels: list[dict]) -> str:
    pieces = []
    for rel in rels:
        attrs = f'Id="{rel["id"]}" Type="{rel["type"]}" Target="{rel["target"]}"'
        if rel.get("target_mode"):
            attrs += f' TargetMode="{rel["target_mode"]}"'
        pieces.append(f"<Relationship {attrs}/>")
    if not rels_xml.strip():
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{REL_NS}">{"".join(pieces)}</Relationships>'
        )
    close_match = re.search(r"</(?:[\w]+:)?Relationships\s*>", rels_xml)
    if close_match is None:
        raise ValueError("docx relationships part is invalid")
    prefix_match = re.search(r"<((?:[\w]+:)?)Relationships\b", rels_xml)
    prefix = prefix_match.group(1) if prefix_match else ""
    addition = "".join(piece.replace("<Relationship ", f"<{prefix}Relationship ", 1) for piece in pieces)
    return rels_xml[: close_match.start()] + addition + rels_xml[close_match.start() :]


def _ensure_content_types(xml: str, package: dict) -> str:
    updated = xml
    for ext, content_type in package["defaults"].items():
        if not ext or f'Extension="{ext}"' in updated:
            continue
        close_match = re.search(r"</(?:[\w]+:)?Types\s*>", updated)
        if close_match is None:
            raise ValueError("docx content types part is invalid")
        prefix_match = re.search(r"<((?:[\w]+:)?)Types\b", updated)
        prefix = prefix_match.group(1) if prefix_match else ""
        updated = (
            updated[: close_match.start()]
            + f'<{prefix}Default Extension="{ext}" ContentType="{content_type}"/>'
            + updated[close_match.start() :]
        )
    for part, content_type in package["overrides"].items():
        if f'PartName="{part}"' in updated:
            continue
        close_match = re.search(r"</(?:[\w]+:)?Types\s*>", updated)
        if close_match is None:
            raise ValueError("docx content types part is invalid")
        prefix_match = re.search(r"<((?:[\w]+:)?)Types\b", updated)
        prefix = prefix_match.group(1) if prefix_match else ""
        updated = (
            updated[: close_match.start()]
            + f'<{prefix}Override PartName="{part}" ContentType="{content_type}"/>'
            + updated[close_match.start() :]
        )
    return updated


def _package_bytes(package: dict) -> bytes:
    xml = ElementTree.tostring(package["document"], encoding="utf-8", xml_declaration=True)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types_xml(package))
        archive.writestr("_rels/.rels", _rels_xml(package["root_rels"]))
        archive.writestr("word/document.xml", xml)
        archive.writestr("word/_rels/document.xml.rels", _rels_xml(package["rels"]))
        for name, data in package["parts"].items():
            archive.writestr(name, data)
    return output.getvalue()


def _content_types_xml(package: dict) -> bytes:
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<Types xmlns="{CT_NS}">',
    ]
    for ext, content_type in package["defaults"].items():
        if ext:
            parts.append(f'<Default Extension="{ext}" ContentType="{content_type}"/>')
    for part, content_type in package["overrides"].items():
        parts.append(f'<Override PartName="{part}" ContentType="{content_type}"/>')
    parts.append("</Types>")
    return "".join(parts).encode("utf-8")


def _rels_xml(rels: list[dict]) -> bytes:
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<Relationships xmlns="{REL_NS}">',
    ]
    for rel in rels:
        attrs = f'Id="{rel["id"]}" Type="{rel["type"]}" Target="{rel["target"]}"'
        if rel.get("target_mode"):
            attrs += f' TargetMode="{rel["target_mode"]}"'
        parts.append(f"<Relationship {attrs}/>")
    parts.append("</Relationships>")
    return "".join(parts).encode("utf-8")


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


def _next_rid(package: dict) -> str:
    rid = f"rId{package['next_rid']}"
    package["next_rid"] += 1
    return rid


def _next_docpr(root) -> int:
    highest = 0
    for node in root.iter("{%s}docPr" % WP_NS):
        try:
            highest = max(highest, int(node.get("id") or 0))
        except ValueError:
            continue
    return highest + 1


def _image_paragraph(package: dict, block: dict):
    data = block.get("data")
    ext = block.get("ext")
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError(f"image was not loaded: {block['path']}")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"image is larger than {MAX_IMAGE_BYTES} bytes")
    ext = "jpeg" if ext == "jpg" else ext
    index = 1
    while f"word/media/image{index}.{ext}" in package["parts"]:
        index += 1
    target = f"media/image{index}.{ext}"
    package["parts"][f"word/{target}"] = bytes(data)
    package["defaults"][ext] = IMAGE_TYPES["jpg" if ext == "jpeg" else ext]
    rid = _next_rid(package)
    package["rels"].append(
        {
            "id": rid,
            "type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            "target": target,
        }
    )
    cx = int(block["width_cm"] * EMU_PER_CM)
    cy = int(block["height_cm"] * EMU_PER_CM)
    docpr = package["next_docpr"]
    package["next_docpr"] += 1
    paragraph = ElementTree.Element(W + "p")
    run = ElementTree.SubElement(paragraph, W + "r")
    drawing = ElementTree.SubElement(run, W + "drawing")
    inline = ElementTree.SubElement(drawing, "{%s}inline" % WP_NS)
    ElementTree.SubElement(inline, "{%s}extent" % WP_NS, {"cx": str(cx), "cy": str(cy)})
    ElementTree.SubElement(inline, "{%s}docPr" % WP_NS, {"id": str(docpr), "name": f"Picture {docpr}"})
    graphic = ElementTree.SubElement(inline, "{%s}graphic" % A_NS)
    data_node = ElementTree.SubElement(
        graphic,
        "{%s}graphicData" % A_NS,
        {"uri": "http://schemas.openxmlformats.org/drawingml/2006/picture"},
    )
    pic = ElementTree.SubElement(data_node, "{%s}pic" % PIC_NS)
    nv = ElementTree.SubElement(pic, "{%s}nvPicPr" % PIC_NS)
    ElementTree.SubElement(nv, "{%s}cNvPr" % PIC_NS, {"id": "0", "name": f"Picture {docpr}"})
    ElementTree.SubElement(nv, "{%s}cNvPicPr" % PIC_NS)
    blip_fill = ElementTree.SubElement(pic, "{%s}blipFill" % PIC_NS)
    ElementTree.SubElement(blip_fill, "{%s}blip" % A_NS, {R + "embed": rid})
    stretch = ElementTree.SubElement(blip_fill, "{%s}stretch" % A_NS)
    ElementTree.SubElement(stretch, "{%s}fillRect" % A_NS)
    sppr = ElementTree.SubElement(pic, "{%s}spPr" % PIC_NS)
    xfrm = ElementTree.SubElement(sppr, "{%s}xfrm" % A_NS)
    ElementTree.SubElement(xfrm, "{%s}off" % A_NS, {"x": "0", "y": "0"})
    ElementTree.SubElement(xfrm, "{%s}ext" % A_NS, {"cx": str(cx), "cy": str(cy)})
    prst = ElementTree.SubElement(sppr, "{%s}prstGeom" % A_NS, {"prst": "rect"})
    ElementTree.SubElement(prst, "{%s}avLst" % A_NS)
    return paragraph


def _chart_paragraph(package: dict, block: dict):
    index = 1
    while f"word/charts/chart{index}.xml" in package["parts"]:
        index += 1
    target = f"charts/chart{index}.xml"
    package["parts"][f"word/{target}"] = _chart_xml(block)
    package["overrides"][f"/word/{target}"] = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
    rid = _next_rid(package)
    package["rels"].append(
        {
            "id": rid,
            "type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart",
            "target": target,
        }
    )
    cx = int(block["width_cm"] * EMU_PER_CM)
    cy = int(block["height_cm"] * EMU_PER_CM)
    docpr = package["next_docpr"]
    package["next_docpr"] += 1
    paragraph = ElementTree.Element(W + "p")
    run = ElementTree.SubElement(paragraph, W + "r")
    drawing = ElementTree.SubElement(run, W + "drawing")
    inline = ElementTree.SubElement(drawing, "{%s}inline" % WP_NS)
    ElementTree.SubElement(inline, "{%s}extent" % WP_NS, {"cx": str(cx), "cy": str(cy)})
    ElementTree.SubElement(inline, "{%s}docPr" % WP_NS, {"id": str(docpr), "name": f"Chart {docpr}"})
    graphic = ElementTree.SubElement(inline, "{%s}graphic" % A_NS)
    data_node = ElementTree.SubElement(
        graphic,
        "{%s}graphicData" % A_NS,
        {"uri": "http://schemas.openxmlformats.org/drawingml/2006/chart"},
    )
    ElementTree.SubElement(data_node, "{%s}chart" % C_NS, {R + "id": rid})
    return paragraph


def _chart_xml(block: dict) -> bytes:
    space = ElementTree.Element("{%s}chartSpace" % C_NS)
    chart = ElementTree.SubElement(space, "{%s}chart" % C_NS)
    plot = ElementTree.SubElement(chart, "{%s}plotArea" % C_NS)
    ElementTree.SubElement(plot, "{%s}layout" % C_NS)
    kind = block["chart"]
    if kind == "pie":
        chart_node = ElementTree.SubElement(plot, "{%s}pieChart" % C_NS)
    elif kind == "line":
        chart_node = ElementTree.SubElement(plot, "{%s}lineChart" % C_NS)
        ElementTree.SubElement(chart_node, "{%s}grouping" % C_NS, {"val": "standard"})
    else:
        chart_node = ElementTree.SubElement(plot, "{%s}barChart" % C_NS)
        ElementTree.SubElement(chart_node, "{%s}barDir" % C_NS, {"val": "col"})
        ElementTree.SubElement(chart_node, "{%s}grouping" % C_NS, {"val": "clustered"})
    for index, series in enumerate(block["series"]):
        ser = ElementTree.SubElement(chart_node, "{%s}ser" % C_NS)
        ElementTree.SubElement(ser, "{%s}idx" % C_NS, {"val": str(index)})
        ElementTree.SubElement(ser, "{%s}order" % C_NS, {"val": str(index)})
        tx = ElementTree.SubElement(ser, "{%s}tx" % C_NS)
        ElementTree.SubElement(tx, "{%s}v" % C_NS).text = series["name"]
        cat = ElementTree.SubElement(ser, "{%s}cat" % C_NS)
        cat_lit = ElementTree.SubElement(cat, "{%s}strLit" % C_NS)
        ElementTree.SubElement(cat_lit, "{%s}ptCount" % C_NS, {"val": str(len(block["categories"]))})
        for point, label in enumerate(block["categories"]):
            pt = ElementTree.SubElement(cat_lit, "{%s}pt" % C_NS, {"idx": str(point)})
            ElementTree.SubElement(pt, "{%s}v" % C_NS).text = label
        val = ElementTree.SubElement(ser, "{%s}val" % C_NS)
        num_lit = ElementTree.SubElement(val, "{%s}numLit" % C_NS)
        ElementTree.SubElement(num_lit, "{%s}formatCode" % C_NS).text = "General"
        ElementTree.SubElement(num_lit, "{%s}ptCount" % C_NS, {"val": str(len(series["values"]))})
        for point, number in enumerate(series["values"]):
            pt = ElementTree.SubElement(num_lit, "{%s}pt" % C_NS, {"idx": str(point)})
            ElementTree.SubElement(pt, "{%s}v" % C_NS).text = str(number)
    if kind != "pie":
        ElementTree.SubElement(chart_node, "{%s}axId" % C_NS, {"val": "1"})
        ElementTree.SubElement(chart_node, "{%s}axId" % C_NS, {"val": "2"})
        cat_ax = ElementTree.SubElement(plot, "{%s}catAx" % C_NS)
        ElementTree.SubElement(cat_ax, "{%s}axId" % C_NS, {"val": "1"})
        scaling = ElementTree.SubElement(cat_ax, "{%s}scaling" % C_NS)
        ElementTree.SubElement(scaling, "{%s}orientation" % C_NS, {"val": "minMax"})
        ElementTree.SubElement(cat_ax, "{%s}delete" % C_NS, {"val": "0"})
        ElementTree.SubElement(cat_ax, "{%s}axPos" % C_NS, {"val": "b"})
        ElementTree.SubElement(cat_ax, "{%s}crossAx" % C_NS, {"val": "2"})
        val_ax = ElementTree.SubElement(plot, "{%s}valAx" % C_NS)
        ElementTree.SubElement(val_ax, "{%s}axId" % C_NS, {"val": "2"})
        scaling = ElementTree.SubElement(val_ax, "{%s}scaling" % C_NS)
        ElementTree.SubElement(scaling, "{%s}orientation" % C_NS, {"val": "minMax"})
        ElementTree.SubElement(val_ax, "{%s}delete" % C_NS, {"val": "0"})
        ElementTree.SubElement(val_ax, "{%s}axPos" % C_NS, {"val": "l"})
        ElementTree.SubElement(val_ax, "{%s}crossAx" % C_NS, {"val": "1"})
    ElementTree.SubElement(chart, "{%s}legend" % C_NS)
    return ElementTree.tostring(space, encoding="utf-8", xml_declaration=True)
