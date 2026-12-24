import importlib.util
import io
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml
from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from checklists_app.models import ProjectWorkspace
from nextcloud_app.mcp_guard import (
    OPEN_DOCUMENT_MESSAGE,
    evaluate_mutating_call,
    remember_onlyoffice_open,
)
from nextcloud_app.models import OnlyOfficeOpenDocument, ProjectAiFileAuditLog
from projects_app.models import ProjectRegistration
from projects_app.office_dsh import resolve_document


REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD_TOKEN = "guard-test-token"


def _load_guard_app():
    path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "app.py"
    spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_app", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NextcloudMcpGuardDjangoTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("mcp-staff", password="x", is_staff=True)
        self.project = ProjectRegistration.objects.create(number=9401, name="MCP", year=2026)
        self.workspace = ProjectWorkspace.objects.create(
            project=self.project,
            disk_path="/Projects/MCP",
            created_by=self.user,
            dsh_ready=True,
            dsh_mount_token="c" * 32,
            dsh_cwd="/mnt/dsh-projects/" + ("c" * 32),
        )
        self.client = Client()

    def _headers(self):
        return {"HTTP_X_MCP_GUARD_TOKEN": GUARD_TOKEN}

    @override_settings(MCP_GUARD_INTERNAL_TOKEN=GUARD_TOKEN)
    def test_write_to_open_onlyoffice_file_is_blocked_and_audited(self):
        remember_onlyoffice_open(self.user, self.workspace, "Reports/open.docx", "a" * 64)
        response = self.client.post(
            "/_internal/nextcloud-mcp/evaluate/",
            data=json.dumps(
                {
                    "tool_name": "nc_webdav_write_file",
                    "arguments": {"path": "Projects/MCP/Reports/open.docx"},
                    "user_id": self.user.pk,
                }
            ),
            content_type="application/json",
            **self._headers(),
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["allowed"])
        self.assertEqual(payload["status"], "blocked_open_in_onlyoffice")
        self.assertIn("OnlyOffice", payload["message"])
        self.assertEqual(payload["message"], OPEN_DOCUMENT_MESSAGE)
        row = ProjectAiFileAuditLog.objects.get()
        self.assertEqual(row.status, ProjectAiFileAuditLog.STATUS_BLOCKED_OPEN)
        self.assertEqual(row.tool_name, "nc_webdav_write_file")
        self.assertEqual(row.user_id, self.user.pk)
        self.assertEqual(row.workspace_id, self.workspace.pk)
        blocked_create = evaluate_mutating_call(
            "nc_webdav_create_docx",
            {"path": "Projects/MCP/Reports/open.docx"},
        )
        self.assertFalse(blocked_create["allowed"])
        self.assertEqual(blocked_create["status"], "blocked_open_in_onlyoffice")
        blocked_append = evaluate_mutating_call(
            "nc_webdav_append_docx",
            {"path": "Projects/MCP/Reports/open.docx"},
        )
        self.assertFalse(blocked_append["allowed"])
        self.assertEqual(blocked_append["status"], "blocked_open_in_onlyoffice")

    @override_settings(MCP_GUARD_INTERNAL_TOKEN=GUARD_TOKEN)
    def test_closed_file_write_is_allowed_and_audited(self):
        response = self.client.post(
            "/_internal/nextcloud-mcp/evaluate/",
            data=json.dumps(
                {
                    "tool_name": "nc_webdav_write_file",
                    "arguments": {"path": "Projects/MCP/Reports/draft.docx"},
                    "user_id": self.user.pk,
                }
            ),
            content_type="application/json",
            **self._headers(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["allowed"])
        row = ProjectAiFileAuditLog.objects.get()
        self.assertEqual(row.status, ProjectAiFileAuditLog.STATUS_ALLOWED)

    @override_settings(MCP_GUARD_INTERNAL_TOKEN=GUARD_TOKEN)
    def test_delete_is_denied_by_policy(self):
        decision = evaluate_mutating_call(
            "nc_webdav_delete_resource",
            {"path": "Projects/MCP/Reports/old.docx"},
        )
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["status"], "denied_policy")
        response = self.client.post(
            "/_internal/nextcloud-mcp/evaluate/",
            data=json.dumps(
                {
                    "tool_name": "nc_webdav_delete_resource",
                    "arguments": {"path": "Projects/MCP/Reports/old.docx"},
                    "user_id": self.user.pk,
                }
            ),
            content_type="application/json",
            **self._headers(),
        )
        self.assertEqual(response.json()["status"], "denied_policy")
        self.assertEqual(
            ProjectAiFileAuditLog.objects.get().status,
            ProjectAiFileAuditLog.STATUS_DENIED_POLICY,
        )

    @override_settings(MCP_GUARD_INTERNAL_TOKEN=GUARD_TOKEN)
    def test_read_evaluate_does_not_write_audit(self):
        response = self.client.post(
            "/_internal/nextcloud-mcp/evaluate/",
            data=json.dumps(
                {
                    "tool_name": "nc_webdav_read_file",
                    "arguments": {"path": "Projects/MCP/Reports/open.docx"},
                }
            ),
            content_type="application/json",
            **self._headers(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["allowed"])
        self.assertEqual(ProjectAiFileAuditLog.objects.count(), 0)

    @override_settings(MCP_GUARD_INTERNAL_TOKEN=GUARD_TOKEN)
    def test_lock_endpoint_reports_open_path(self):
        remember_onlyoffice_open(self.user, self.workspace, "live.docx", "b" * 64)
        response = self.client.get(
            "/_internal/nextcloud-mcp/onlyoffice-lock/",
            {"path": "/Projects/MCP/live.docx"},
            **self._headers(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["open"])

    def test_internal_endpoints_reject_missing_token(self):
        response = self.client.get(
            "/_internal/nextcloud-mcp/onlyoffice-lock/",
            {"path": "Projects/MCP/live.docx"},
        )
        self.assertEqual(response.status_code, 403)

    def test_panel_resolve_records_open_document(self):
        resolved = resolve_document(
            self.user,
            ["https://cloud.example/remote.php/dav/files/owner/Projects/MCP/live.docx"],
        )
        row = OnlyOfficeOpenDocument.objects.get(file_key=resolved["file_key"])
        self.assertEqual(row.path, "Projects/MCP/live.docx")
        self.assertGreater(row.expires_at, timezone.now())


class NextcloudMcpGuardProcessTests(SimpleTestCase):
    def test_read_tools_are_passthrough(self):
        guard = _load_guard_app()
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "nc_webdav_read_file", "arguments": {"path": "a.docx"}},
        }
        self.assertIsNone(guard.inspect_rpc_for_guard(payload))
        listing = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "nc_webdav_list_directory", "arguments": {"path": ""}},
        }
        self.assertIsNone(guard.inspect_rpc_for_guard(listing))

    def test_delete_is_blocked_without_upstream(self):
        guard = _load_guard_app()
        payload = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "nc_webdav_delete_resource",
                "arguments": {"path": "a.docx"},
            },
        }
        decision = guard.inspect_rpc_for_guard(payload)
        self.assertIsNotNone(decision)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["status"], "denied_policy")

    def test_docx_text_edit_replaces_paragraph_text(self):
        office_path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "office_edit.py"
        spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_office_edit", office_path)
        office = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(office)
        document_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Тест доступа</w:t></w:r></w:p></w:body>"
            "</w:document>"
        )
        raw = io.BytesIO()
        with __import__("zipfile").ZipFile(raw, "w") as archive:
            archive.writestr("word/document.xml", document_xml)
        updated, replacements = office.apply_docx_edits(
            raw.getvalue(),
            [{"old_string": "Тест доступа", "new_string": "Тест доступа\nПроба"}],
        )
        self.assertEqual(replacements, 1)
        with __import__("zipfile").ZipFile(io.BytesIO(updated)) as archive:
            xml = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("Проба", xml)
        self.assertEqual(office.extract_docx_text(raw.getvalue()), "Тест доступа")
        rewritten = office.rewrite_tools_list(
            {
                "result": {
                    "tools": [
                        {"name": "nc_webdav_edit_file", "description": "text only"},
                        {"name": "nc_webdav_read_file", "description": "read"},
                    ]
                }
            }
        )
        self.assertIn(".docx", rewritten["result"]["tools"][0]["description"])
        self.assertIn("file id", rewritten["result"]["tools"][0]["description"])
        self.assertIn("file id", rewritten["result"]["tools"][1]["description"])
        self.assertIn("visible paragraph text", rewritten["result"]["tools"][1]["description"])
        created = [tool for tool in rewritten["result"]["tools"] if tool.get("name") == "nc_webdav_create_docx"]
        self.assertEqual(len(created), 1)
        self.assertIn("blocks", created[0]["description"])
        self.assertIn("image", created[0]["description"])
        appended = [tool for tool in rewritten["result"]["tools"] if tool.get("name") == "nc_webdav_append_docx"]
        self.assertEqual(len(appended), 1)

    def test_create_docx_builds_paragraphs_heading_and_table(self):
        create_path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "office_create.py"
        spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_office_create", create_path)
        create = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(create)
        office_path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "office_edit.py"
        office_spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_office_edit_create", office_path)
        office = importlib.util.module_from_spec(office_spec)
        office_spec.loader.exec_module(office)
        simple = create.build_docx(create.blocks_from_arguments({"text": "Тест"}))
        self.assertEqual(office.extract_docx_text(simple), "Тест")
        document = create.build_docx(
            create.blocks_from_arguments(
                {
                    "blocks": [
                        {"type": "heading", "level": 1, "text": "Отчёт"},
                        {"type": "paragraph", "text": "Первый абзац"},
                        {"type": "table", "rows": [["Показатель", "Значение"], ["Запас", "12"]]},
                    ]
                }
            )
        )
        extracted = office.extract_docx_text(document)
        self.assertIn("Отчёт", extracted)
        self.assertIn("Первый абзац", extracted)
        self.assertIn("Запас", extracted)
        self.assertIn("12", extracted)
        with self.assertRaises(ValueError):
            create.blocks_from_arguments({"text": "Тест", "blocks": [{"type": "paragraph", "text": "x"}]})
        with self.assertRaises(ValueError):
            create.blocks_from_arguments(
                {"blocks": [{"type": "image", "path": "https://example.com/a.png"}]}
            )

    def test_create_docx_embeds_picture_and_chart_and_appends(self):
        create_path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "office_create.py"
        spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_office_create_media", create_path)
        create = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(create)
        office_path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "office_edit.py"
        office_spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_office_edit_media", office_path)
        office = importlib.util.module_from_spec(office_spec)
        office_spec.loader.exec_module(office)
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        blocks = create.blocks_from_arguments(
            {
                "blocks": [
                    {"type": "paragraph", "text": "Схема"},
                    {"type": "image", "path": "Figures/plan.png", "caption": "План участка"},
                    {
                        "type": "chart",
                        "chart": "bar",
                        "categories": ["A", "B"],
                        "series": [{"name": "Запас", "values": [3, 5]}],
                        "caption": "Запасы",
                    },
                ]
            }
        )
        attached = create.attach_image_bytes(
            blocks,
            {"Figures/plan.png": (png, create.detect_image_ext(png, "Figures/plan.png"))},
        )
        document = create.build_docx(attached)
        extracted = office.extract_docx_text(document)
        self.assertIn("Схема", extracted)
        self.assertIn("План участка", extracted)
        self.assertIn("Запасы", extracted)
        with __import__("zipfile").ZipFile(io.BytesIO(document)) as archive:
            names = set(archive.namelist())
            self.assertIn("word/media/image1.png", names)
            self.assertIn("word/charts/chart1.xml", names)
            chart_xml = archive.read("word/charts/chart1.xml").decode("utf-8")
        self.assertIn("barChart", chart_xml)
        self.assertIn("Запас", chart_xml)
        appended = create.append_docx(
            document,
            create.blocks_from_arguments({"text": "Хвост"}),
        )
        self.assertIn("Хвост", office.extract_docx_text(appended))
        with __import__("zipfile").ZipFile(io.BytesIO(appended)) as archive:
            self.assertIn("word/media/image1.png", archive.namelist())
            self.assertIn("word/charts/chart1.xml", archive.namelist())

    def test_append_docx_preserves_existing_word_package(self):
        create_path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "office_create.py"
        spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_office_create_preserve", create_path)
        create = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(create)
        office_path = REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "office_edit.py"
        office_spec = importlib.util.spec_from_file_location("nextcloud_mcp_guard_office_edit_preserve", office_path)
        office = importlib.util.module_from_spec(office_spec)
        office_spec.loader.exec_module(office)
        source = (REPO_ROOT / "macroops_app" / "assets" / "blank_with_footnotes.docx").read_bytes()
        appended = create.append_docx(source, create.blocks_from_arguments({"text": "Хвост"}))
        self.assertIn("Хвост", office.extract_docx_text(appended))
        with __import__("zipfile").ZipFile(io.BytesIO(appended)) as archive:
            document_xml = archive.read("word/document.xml").decode("utf-8")
            root_rels = archive.read("_rels/.rels").decode("utf-8")
        ignorable = __import__("re").search(r'Ignorable="([^"]*)"', document_xml)
        self.assertIsNotNone(ignorable)
        declared = set(__import__("re").findall(r"xmlns:([A-Za-z0-9]+)=", document_xml[:4000]))
        missing = [prefix for prefix in ignorable.group(1).split() if prefix not in declared]
        self.assertEqual(missing, [])
        self.assertIn("docProps/core.xml", root_rels)
        self.assertIn("docProps/app.xml", root_rels)

        hyperlink = io.BytesIO()
        with __import__("zipfile").ZipFile(hyperlink, "w") as archive:
            archive.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/word/document.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                "</Types>",
            )
            archive.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                'Target="word/document.xml"/>'
                "</Relationships>",
            )
            archive.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<w:body><w:p><w:hyperlink r:id="rId5"><w:r><w:t>сайт</w:t></w:r></w:hyperlink></w:p>'
                "<w:sectPr/></w:body></w:document>",
            )
            archive.writestr(
                "word/_rels/document.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId5" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                'Target="https://example.com" TargetMode="External"/>'
                "</Relationships>",
            )
        linked = create.append_docx(hyperlink.getvalue(), create.blocks_from_arguments({"text": "хвост"}))
        with __import__("zipfile").ZipFile(io.BytesIO(linked)) as archive:
            rels = archive.read("word/_rels/document.xml.rels").decode("utf-8")
        self.assertIn('TargetMode="External"', rels)
        self.assertIn("https://example.com", rels)

    def test_guard_tool_results_include_result_type(self):
        guard = _load_guard_app()
        blocked = guard.blocked_rpc_response(7, "denied")
        self.assertEqual(blocked["result"]["resultType"], "complete")
        self.assertTrue(blocked["result"]["isError"])
        success = guard.tool_call_result(
            [{"type": "text", "text": "ok"}],
            is_error=False,
            structured={"success": True},
        )
        self.assertEqual(success["resultType"], "complete")
        self.assertEqual(success["structuredContent"]["success"], True)
        source = (REPO_ROOT / "deploy" / "nextcloud-mcp" / "guard" / "app.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("LOCK_CHECK_FAILED_MESSAGE", source)
        self.assertNotIn(
            '"message": OPEN_DOCUMENT_MESSAGE,\n            "path": "",',
            source,
        )
        forwarded = guard.tool_params_from_rpc(
            {
                "params": {
                    "name": "nc_webdav_edit_file",
                    "arguments": {"path": "a.docx"},
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities": {},
                    },
                }
            },
            "nc_webdav_read_file",
            {"path": "a.docx", "parse_document": "raw"},
        )
        self.assertEqual(
            forwarded["_meta"]["io.modelcontextprotocol/protocolVersion"],
            "2026-07-28",
        )
        self.assertEqual(forwarded["name"], "nc_webdav_read_file")

        class HeaderHandler:
            headers = {
                "Mcp-Name": "nc_webdav_edit_file",
                "Mcp-Method": "tools/call",
                "Mcp-Param-Path": "a.docx",
                "MCP-Protocol-Version": "2026-07-28",
            }

        rewritten = guard.upstream_headers(
            HeaderHandler(),
            {
                "method": "tools/call",
                "params": {"name": "nc_webdav_read_file", "arguments": {"path": "a.docx"}},
            },
        )
        self.assertEqual(rewritten["Mcp-Name"], "nc_webdav_read_file")
        self.assertEqual(rewritten["Mcp-Method"], "tools/call")
        self.assertEqual(rewritten["MCP-Protocol-Version"], "2026-07-28")
        self.assertFalse(any(key.lower().startswith("mcp-param-") for key in rewritten))

    def test_file_id_refs_are_detected(self):
        guard = _load_guard_app()
        self.assertEqual(guard.file_id_from_ref("76394"), "76394")
        self.assertEqual(guard.file_id_from_ref("/f/76394"), "76394")
        self.assertEqual(
            guard.file_id_from_ref("https://cloud.imcmontanai.ru/f/76394"),
            "76394",
        )
        self.assertEqual(
            guard.file_id_from_ref("https://cloud.imcmontanai.ru/index.php/f/76394"),
            "76394",
        )
        self.assertEqual(
            guard.file_id_from_ref("376300020RU SS Милькан/09 Итоговый отчет/Новый документ.docx"),
            "",
        )
        self.assertEqual(guard._path_for_file_id(
            [
                {"file_id": 76388, "path": "Новый документ.docx"},
                {"file_id": 76394, "path": "376300020RU SS Милькан/09 Итоговый отчет/Новый документ.docx"},
            ],
            "76394",
        ), "376300020RU SS Милькан/09 Итоговый отчет/Новый документ.docx")

    def test_numeric_create_and_destination_paths_stay_literal(self):
        guard = _load_guard_app()
        resolved_ids = []

        def fake_resolve(handler, payload, file_id):
            resolved_ids.append(file_id)
            return "resolved/" + file_id

        guard.resolve_file_id_path = fake_resolve

        create_payload = {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "nc_webdav_create_directory",
                "arguments": {"path": "2027"},
            },
        }
        self.assertFalse(guard.rewrite_file_id_arguments(None, create_payload))
        self.assertEqual(create_payload["params"]["arguments"]["path"], "2027")

        write_payload = {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "nc_webdav_write_file",
                "arguments": {"path": "2027", "content": "x"},
            },
        }
        self.assertFalse(guard.rewrite_file_id_arguments(None, write_payload))
        self.assertEqual(write_payload["params"]["arguments"]["path"], "2027")

        move_payload = {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {
                "name": "nc_webdav_move_resource",
                "arguments": {"source_path": "76394", "destination_path": "2027"},
            },
        }
        self.assertTrue(guard.rewrite_file_id_arguments(None, move_payload))
        self.assertEqual(move_payload["params"]["arguments"]["source_path"], "resolved/76394")
        self.assertEqual(move_payload["params"]["arguments"]["destination_path"], "2027")

        copy_payload = {
            "jsonrpc": "2.0",
            "id": 14,
            "method": "tools/call",
            "params": {
                "name": "nc_webdav_copy_resource",
                "arguments": {
                    "source_path": "/f/76394",
                    "destination_path": "2027",
                },
            },
        }
        self.assertTrue(guard.rewrite_file_id_arguments(None, copy_payload))
        self.assertEqual(copy_payload["params"]["arguments"]["source_path"], "resolved/76394")
        self.assertEqual(copy_payload["params"]["arguments"]["destination_path"], "2027")

        read_payload = {
            "jsonrpc": "2.0",
            "id": 15,
            "method": "tools/call",
            "params": {
                "name": "nc_webdav_read_file",
                "arguments": {"path": "76394"},
            },
        }
        self.assertTrue(guard.rewrite_file_id_arguments(None, read_payload))
        self.assertEqual(read_payload["params"]["arguments"]["path"], "resolved/76394")

        share_payload = {
            "jsonrpc": "2.0",
            "id": 16,
            "method": "tools/call",
            "params": {
                "name": "nc_webdav_edit_file",
                "arguments": {"path": "/f/76394", "edits": []},
            },
        }
        self.assertTrue(guard.rewrite_file_id_arguments(None, share_payload))
        self.assertEqual(share_payload["params"]["arguments"]["path"], "resolved/76394")
        self.assertEqual(resolved_ids, ["76394", "76394", "76394", "76394"])

    def test_file_id_resolution_forwards_mcp_meta_envelope(self):
        guard = _load_guard_app()
        captured = []
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }

        def fake_upstream(handler, payload):
            captured.append(payload)
            name = payload["params"]["name"]
            if name == "nc_webdav_search_files":
                structured = {"results": []}
            else:
                structured = {
                    "files": [
                        {
                            "file_id": "76394",
                            "path": "376300020RU SS Милькан/09 Итоговый отчет/Новый документ.docx",
                            "is_directory": False,
                        }
                    ]
                }
            return {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "result": {
                    "structuredContent": structured,
                    "content": [{"type": "text", "text": json.dumps(structured)}],
                },
            }

        previous = guard.call_upstream_rpc
        guard.call_upstream_rpc = fake_upstream
        try:
            path = guard.resolve_file_id_path(
                None,
                {
                    "jsonrpc": "2.0",
                    "id": 21,
                    "method": "tools/call",
                    "params": {
                        "name": "nc_webdav_read_file",
                        "arguments": {"path": "/f/76394"},
                        "_meta": meta,
                    },
                },
                "76394",
            )
        finally:
            guard.call_upstream_rpc = previous
        self.assertEqual(
            path,
            "376300020RU SS Милькан/09 Итоговый отчет/Новый документ.docx",
        )
        self.assertGreaterEqual(len(captured), 2)
        for payload in captured:
            self.assertEqual(payload["params"]["_meta"], meta)
            self.assertIn(
                payload["params"]["name"],
                {"nc_webdav_search_files", "nc_webdav_list_directory"},
            )

    def test_sse_upstream_is_forwarded_before_close(self):
        guard = _load_guard_app()

        class SseUpstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(b"data: {\"n\":1}\n\n")
                self.wfile.flush()
                time.sleep(1.2)
                self.wfile.write(b"data: {\"n\":2}\n\n")
                self.wfile.flush()

        class FakeClient:
            command = "GET"
            path = "/mcp"
            headers = {}
            close_connection = False

            def __init__(self):
                self.status = None
                self.headers_out = []
                self.wfile = io.BytesIO()

            def send_response(self, status):
                self.status = status

            def send_header(self, key, value):
                self.headers_out.append((key, value))

            def end_headers(self):
                return

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), SseUpstream)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        previous = guard.UPSTREAM_URL
        guard.UPSTREAM_URL = f"http://127.0.0.1:{upstream.server_address[1]}"
        client = FakeClient()
        worker = threading.Thread(target=guard.proxy_upstream, args=(client, b""), daemon=True)
        try:
            worker.start()
            deadline = time.time() + 0.8
            seen = b""
            while time.time() < deadline:
                seen = client.wfile.getvalue()
                if b'"n":1' in seen:
                    break
                time.sleep(0.05)
            self.assertIn(b'"n":1', seen)
            self.assertNotIn(b'"n":2', seen)
            worker.join(timeout=3)
            self.assertIn(b'"n":2', client.wfile.getvalue())
            self.assertEqual(client.status, 200)
        finally:
            guard.UPSTREAM_URL = previous
            upstream.shutdown()
            upstream.server_close()

    def test_post_proxy_sends_content_length_once(self):
        guard = _load_guard_app()

        class JsonUpstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def do_POST(self):
                body = b'{"ok":true}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class FakeClient:
            command = "POST"
            path = "/mcp"
            headers = {}
            close_connection = False

            def __init__(self):
                self.status = None
                self.headers_out = []
                self.wfile = io.BytesIO()

            def send_response(self, status):
                self.status = status

            def send_header(self, key, value):
                self.headers_out.append((key, value))

            def end_headers(self):
                return

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), JsonUpstream)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        previous = guard.UPSTREAM_URL
        guard.UPSTREAM_URL = f"http://127.0.0.1:{upstream.server_address[1]}"
        client = FakeClient()
        try:
            guard.proxy_upstream(client, b"{}")
            lengths = [
                value
                for key, value in client.headers_out
                if key.lower() == "content-length"
            ]
            self.assertEqual(client.status, 401)
            self.assertEqual(lengths, ["11"])
            self.assertEqual(client.wfile.getvalue(), b'{"ok":true}')
        finally:
            guard.UPSTREAM_URL = previous
            upstream.shutdown()
            upstream.server_close()

class NextcloudMcpDeployConfigTests(SimpleTestCase):
    root = REPO_ROOT

    def test_compose_pins_unmodified_upstream_and_login_flow(self):
        compose = yaml.safe_load(
            (self.root / "deploy" / "nextcloud-mcp" / "docker-compose.yml").read_text(encoding="utf-8")
        )
        upstream = compose["services"]["nextcloud-mcp"]
        guard = compose["services"]["nextcloud-mcp-guard"]
        self.assertEqual(
            upstream["image"],
            "${NEXTCLOUD_MCP_IMAGE:-ghcr.io/cbcoutinho/nextcloud-mcp-server:0.272.4}",
        )
        self.assertEqual(
            upstream["command"],
            ["--transport", "streamable-http", "--oauth", "--enable-app", "webdav"],
        )
        self.assertNotIn("build", upstream)
        self.assertEqual(upstream["ports"], ["127.0.0.1:${NEXTCLOUD_MCP_PORT:-4051}:8000"])
        self.assertEqual(guard["ports"], ["127.0.0.1:${NEXTCLOUD_MCP_GUARD_PORT:-4050}:4050"])
        self.assertIn("opencode_llm", compose["networks"])
        self.assertTrue(compose["networks"]["opencode_llm"]["internal"])
        self.assertTrue(compose["networks"]["nextcloud_mcp_internal"]["internal"])
        self.assertNotIn("nextcloud-mcp", str(guard.get("ports")))
        self.assertIn("cloud.imcmontanai.ru:host-gateway", upstream.get("extra_hosts") or [])
        self.assertEqual(guard["environment"]["DJANGO_INTERNAL_HOST"], "localhost")
        prod_settings = (self.root / "settings" / "prod.py").read_text(encoding="utf-8")
        self.assertIn('("localhost", "127.0.0.1")', prod_settings)

        env_text = (self.root / "deploy" / "nextcloud-mcp" / "nextcloud-mcp.env.example").read_text(
            encoding="utf-8"
        )
        self.assertIn("MCP_DEPLOYMENT_MODE=login_flow", env_text)
        self.assertIn("NEXTCLOUD_OIDC_CLIENT_ID=", env_text)
        self.assertIn("NEXTCLOUD_OIDC_CLIENT_SECRET=", env_text)
        self.assertIn("CIMD_ALLOWED_HOSTS=opencode.ai", env_text)
        self.assertNotIn("ENABLE_DCR=true", env_text)
        self.assertIn("TOKEN_ENCRYPTION_KEY=", env_text)
        self.assertIn("TOKEN_STORAGE_DB=/app/data/tokens.db", env_text)
        self.assertIn("NEXTCLOUD_HOST=", env_text)
        self.assertIn("NEXTCLOUD_MCP_SERVER_URL=", env_text)
        self.assertIn("MCP_GUARD_INTERNAL_TOKEN=", env_text)
        self.assertIn("ghcr.io/cbcoutinho/nextcloud-mcp-server:0.272.4", env_text)
        self.assertNotIn("NEXTCLOUD_PASSWORD=", env_text)
        self.assertNotIn("nextcloud-mcp-server:latest", env_text)

        nginx = (self.root / "deploy" / "nextcloud-mcp" / "nginx-mcp.example.conf").read_text(
            encoding="utf-8"
        )
        self.assertIn("location = /.well-known/oauth-protected-resource/nextcloud-mcp", nginx)
        self.assertIn(
            "proxy_pass http://127.0.0.1:4051/.well-known/oauth-protected-resource;",
            nginx,
        )
        self.assertIn("location = /.well-known/oauth-authorization-server/nextcloud-mcp", nginx)
        self.assertIn(
            "proxy_pass http://127.0.0.1:4051/.well-known/oauth-authorization-server;",
            nginx,
        )
        self.assertIn("location = /nextcloud-mcp/mcp", nginx)
        self.assertIn("proxy_pass http://127.0.0.1:4050/mcp;", nginx)

    def test_opencode_v2_permissions_deny_delete_and_ask_on_overwrite(self):
        template = json.loads(
            (self.root / "deploy" / "opencode" / "opencode.json.template").read_text(encoding="utf-8")
        )
        server = template["mcp"]["servers"]["nextcloud"]
        self.assertEqual(server["type"], "remote")
        self.assertEqual(
            server["url"],
            "https://cloud.imcmontanai.ru/nextcloud-mcp/mcp",
        )
        rules = {(item["action"], item["effect"]) for item in template["permissions"]}
        self.assertIn(("nextcloud_nc_webdav_read_file", "allow"), rules)
        self.assertIn(("nextcloud_nc_webdav_list_directory", "allow"), rules)
        self.assertIn(("nextcloud_nc_webdav_write_file", "ask"), rules)
        self.assertIn(("nextcloud_nc_webdav_edit_file", "ask"), rules)
        self.assertIn(("nextcloud_nc_webdav_create_docx", "ask"), rules)
        self.assertIn(("nextcloud_nc_webdav_append_docx", "ask"), rules)
        self.assertIn(("nextcloud_nc_webdav_move_resource", "ask"), rules)
        self.assertIn(("nextcloud_nc_webdav_delete*", "deny"), rules)
        self.assertNotIn(("nextcloud_nc_webdav_delete_resource", "allow"), rules)
        self.assertNotIn(("nextcloud_nc_webdav_delete_resource", "ask"), rules)
        self.assertIn(("shell", "deny"), rules)
        self.assertIn(("execute", "deny"), rules)
        self.assertIn(("grep", "deny"), rules)
        self.assertIn(("glob", "deny"), rules)
        self.assertIn(("read", "deny"), rules)
        policy_resources = {item["resource"] for item in template["policies"]}
        self.assertIn("shell:*", policy_resources)
        self.assertIn("execute:*", policy_resources)
        self.assertIn("grep:*", policy_resources)
        self.assertIn("read:/home/opencode/.local/*", policy_resources)
        self.assertEqual(
            template["providers"]["corporate-gateway"]["body"]["enable_thinking"],
            False,
        )
        agents = (self.root / "deploy" / "opencode" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("nextcloud_nc_webdav_edit_file", agents)
        self.assertIn(".docx", agents)
        self.assertIn("номер файла", agents)
        self.assertIn("nc_webdav_write_file", agents)
        self.assertIn("nextcloud_nc_webdav_create_docx", agents)
        self.assertIn("nextcloud_nc_webdav_append_docx", agents)
        self.assertIn("PNG, JPEG или GIF", agents)
        dockerfile = (self.root / "deploy" / "opencode" / "Dockerfile").read_text(encoding="utf-8")
        local_dockerfile = (self.root / "deploy" / "opencode" / "Dockerfile.local").read_text(encoding="utf-8")
        for image in (dockerfile, local_dockerfile):
            self.assertNotIn("libreoffice-writer", image)
            self.assertNotIn("python-docx==1.1.2", image)
            self.assertIn("python3", image)
        self.assertIn("/f/76394", agents)
        self.assertIn("id файла", agents)


    def test_deploy_hook_syncs_stack_and_does_not_touch_dsh_or_nginx(self):
        workflow = (self.root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("sync-nextcloud-mcp.sh", workflow)
        self.assertIn("/opt/nextcloud-mcp", workflow)
        self.assertIn("NEXTCLOUD_MCP_CHANGED=1", workflow)
        self.assertIn("Deploy does not reload nginx", workflow)
        self.assertNotIn("systemctl reload nginx", workflow)
        hook = workflow.split("== Nextcloud MCP and guard ==", 1)[1].split("== Install checklist sort worker ==", 1)[0]
        self.assertNotIn("sync-sidecar.sh", hook)
        self.assertNotIn("dsh-healthcheck", hook)
        self.assertIn("/opt/dsh is not touched", workflow)
        self.assertIn("RuntimeDirectoryPreserve=yes", workflow)
        restart_at = workflow.index("== Restart Django services ==")
        recreate_at = workflow.index("== Recreate Nextcloud MCP guard after gunicorn restart ==")
        self.assertLess(restart_at, recreate_at)
        self.assertIn("--force-recreate --no-deps nextcloud-mcp-guard", workflow)
        preliminary = workflow.split("== Nextcloud MCP and guard ==", 1)[1].split(
            "== Restart Django services ==", 1
        )[0]
        self.assertIn('sudo bash "$NEXTCLOUD_MCP_ROOT/healthcheck.sh"', preliminary)
        self.assertNotIn("REQUIRE_DJANGO_SOCKET=1", preliminary)
        after_recreate = workflow.split(
            "== Recreate Nextcloud MCP guard after gunicorn restart ==", 1
        )[1]
        self.assertIn("REQUIRE_DJANGO_SOCKET=1", after_recreate)
        health = (self.root / "deploy" / "nextcloud-mcp" / "healthcheck.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("/run/ai_app/ai_app.sock", health)
        self.assertIn('REQUIRE_DJANGO_SOCKET="${REQUIRE_DJANGO_SOCKET:-0}"', health)

    def test_sync_and_healthcheck_scripts_are_valid_bash(self):
        for name in ("sync-nextcloud-mcp.sh", "healthcheck.sh"):
            script = self.root / "deploy" / "nextcloud-mcp" / name
            result = subprocess.run(["bash", "-n", str(script)], check=False, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        compiled = subprocess.run(
            [
                sys.executable,
                "-m",
                "py_compile",
                str(self.root / "deploy" / "nextcloud-mcp" / "guard" / "app.py"),
                str(self.root / "deploy" / "nextcloud-mcp" / "guard" / "office_edit.py"),
                str(self.root / "deploy" / "nextcloud-mcp" / "guard" / "office_create.py"),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(compiled.returncode, 0, compiled.stderr)

    def test_sync_script_does_not_overwrite_secrets_or_token_db(self):
        script = self.root / "deploy" / "nextcloud-mcp" / "sync-nextcloud-mcp.sh"
        self.assertIn('chown 1000:0 "$NEXTCLOUD_MCP_ROOT/data"', script.read_text(encoding="utf-8"))
        with __import__("tempfile").TemporaryDirectory() as raw:
            dest = Path(raw) / "opt-mcp"
            dest.mkdir()
            secret = dest / "nextcloud-mcp.env"
            secret.write_text("TOKEN_ENCRYPTION_KEY=keep-me\n", encoding="utf-8")
            token_db = dest / "data" / "tokens.db"
            token_db.parent.mkdir()
            token_db.write_text("db\n", encoding="utf-8")
            first = subprocess.run(
                ["bash", str(script), str(self.root), str(dest)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("NEXTCLOUD_MCP_CHANGED=1", first.stdout)
            self.assertEqual(secret.read_text(encoding="utf-8"), "TOKEN_ENCRYPTION_KEY=keep-me\n")
            self.assertEqual(token_db.read_text(encoding="utf-8"), "db\n")
            self.assertTrue((dest / "guard" / "app.py").is_file())
            self.assertTrue((dest / "guard" / "office_edit.py").is_file())
            self.assertTrue((dest / "guard" / "office_create.py").is_file())
            second = subprocess.run(
                ["bash", str(script), str(self.root), str(dest)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("NEXTCLOUD_MCP_CHANGED=0", second.stdout)
