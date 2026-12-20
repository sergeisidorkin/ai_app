import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from checklists_app.models import ProjectWorkspace
from core.opencode_client import OpenCodeClient, parse_sse_data
from projects_app.models import ProjectRegistration
from projects_app.office_ai import (
    OfficeAiError,
    live_context_path,
    resolve_office_document,
    start_turn,
    stream_turn,
    write_user_live_context,
)
from projects_app.office_dsh import issue_document_token, issue_user_token, resolve_document


class FakeOpenCode:
    def __init__(self, events=None, answer=""):
        self.directories = []
        self.prompts = []
        self.interrupted = False
        self.events = events or [
            {"type": "session.text.delta", "data": {"sessionID": "ses-1", "delta": "черновик"}},
            {"type": "session.execution.succeeded", "data": {"sessionID": "ses-1"}},
        ]
        self.answer = answer

    def create_session(self, directory, title=""):
        self.directories.append(directory)
        return "ses-1"

    def prompt(self, session_id, text):
        self.prompts.append((session_id, text))

    def iter_events(self, session_id):
        yield from self.events

    def latest_assistant_text(self, session_id):
        return self.answer

    def interrupt(self, session_id):
        self.interrupted = True


class FakeHttp:
    def __init__(self):
        self.calls = []

    def request(self, method, url, json=None, auth=None, timeout=None):
        self.calls.append((method, url, json, auth))
        if url.endswith("/api/session"):
            body = {"data": {"id": "ses-9"}}
        else:
            body = {"data": {"id": "msg-1"}}
        return type("Resp", (), {"status_code": 200, "content": b"{}", "json": lambda self: body})()

    def get(self, url, auth=None, stream=False, timeout=None, headers=None):
        self.calls.append(("GET", url, None, auth))
        lines = [
            "data: {\"type\":\"session.text.delta\",\"data\":{\"sessionID\":\"ses-9\",\"delta\":\"ok\"}}",
            "data: {\"type\":\"session.execution.succeeded\",\"data\":{\"sessionID\":\"ses-9\"}}",
        ]
        return type(
            "Resp",
            (),
            {
                "status_code": 200,
                "iter_lines": lambda self, decode_unicode=True: lines,
                "close": lambda self: None,
            },
        )()


@override_settings(
    OFFICE_AI_OPENCODE_ENABLED=True,
    OFFICE_DSH_ENABLED=True,
    OFFICE_DSH_PLUGIN_ORIGINS=["https://office.imcmontanai.ru"],
)
class OfficeAiBridgeTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.users_root = Path(self.tmp.name) / "users"
        self.users_root.mkdir()
        self.root_settings = override_settings(OFFICE_AI_USERS_ROOT=str(self.users_root))
        self.root_settings.enable()
        self.staff = User.objects.create_user("ai-staff", password="secret", is_staff=True)
        self.other = User.objects.create_user("ai-other", password="secret", is_staff=True)
        self.project = ProjectRegistration.objects.create(number=9201, name="Мост AI", year=2026)
        self.workspace = ProjectWorkspace.objects.create(
            project=self.project,
            disk_path="/Projects/Alpha",
            created_by=self.staff,
            dsh_ready=True,
            dsh_mount_token="a" * 32,
            dsh_cwd="/mnt/dsh-projects/" + ("a" * 32),
        )

    def tearDown(self):
        self.root_settings.disable()
        self.tmp.cleanup()

    def test_resolve_document_uses_the_ready_workspace(self):
        url = "https://cloud.example/remote.php/dav/files/owner/Projects/Alpha/report.docx"
        resolved = resolve_office_document(self.staff, [url])
        self.assertEqual(resolved["project_id"], self.project.pk)
        self.assertEqual(len(resolved["file_key"]), 64)
        self.assertTrue(resolved["relative_path"].endswith("report.docx"))
        self.assertIn("Projects/Alpha", resolved["relative_path"])
        denied = self.client.post(
            "/office/ai/resolve/",
            data=json.dumps({"document_urls": [url]}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer " + issue_user_token(self.other),
        )
        self.assertEqual(denied.status_code, 403)

    def test_live_context_is_isolated_by_user(self):
        file_key = "b" * 64
        first = write_user_live_context(self.staff.pk, file_key, "текст сотрудника")
        second = write_user_live_context(self.other.pk, file_key, "текст другого")
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_text(encoding="utf-8"), "текст сотрудника")
        self.assertEqual(second.read_text(encoding="utf-8"), "текст другого")
        self.assertEqual(live_context_path(self.staff.pk, file_key), first)
        self.assertNotIn(f"u-{self.other.pk}", str(first))

    def test_turn_writes_live_context_and_opens_the_project_directory(self):
        file_key = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )["file_key"]
        client = FakeOpenCode()
        turn = start_turn(
            self.staff,
            self.workspace,
            file_key,
            "Что в документе?",
            "фрагмент",
            "",
            "полный текст",
            client=client,
        )
        snapshot = live_context_path(self.staff.pk, file_key).read_text(encoding="utf-8")
        self.assertIn("полный текст", snapshot)
        self.assertIn("фрагмент", snapshot)
        self.assertEqual(len(client.directories), 1)
        self.assertTrue(client.directories[0].startswith("/projects/"))
        self.assertIn("Мост AI", client.directories[0])
        self.assertIn("/home/opencode/live-context/" + file_key + ".md", client.prompts[0][1])
        self.assertEqual(turn.chat.opencode_session_id, "ses-1")

    def test_stream_emits_sse_deltas(self):
        file_key = "c" * 64
        client = FakeOpenCode()
        turn = start_turn(
            self.staff,
            self.workspace,
            file_key,
            "Сократи",
            "",
            "shorten",
            "абзац",
            client=client,
        )
        body = "".join(stream_turn(turn, client=client))
        self.assertIn("data: ", body)
        self.assertIn("черновик", body)
        self.assertIn('"type": "done"', body)
        turn.refresh_from_db()
        self.assertEqual(turn.status, "done")
        self.assertEqual(turn.answer, "черновик")

    @patch("projects_app.office_ai.client_for_user")
    def test_http_stream_is_event_stream(self, client_for_user):
        client_for_user.return_value = FakeOpenCode()
        token = issue_document_token(self.staff, self.workspace, "d" * 64)
        started = self.client.post(
            "/office/ai/turns/",
            data=json.dumps(
                {
                    "prompt": "Проверь",
                    "selection": "12 м",
                    "document_text": "абзац 12 м",
                }
            ),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer " + token,
        )
        self.assertEqual(started.status_code, 200, started.content)
        turn_id = started.json()["turn_id"]
        streamed = self.client.get(
            f"/office/ai/stream/{turn_id}/",
            HTTP_AUTHORIZATION="Bearer " + token,
        )
        self.assertEqual(streamed.status_code, 200)
        self.assertEqual(streamed["Content-Type"], "text/event-stream")
        self.assertEqual(streamed["X-Accel-Buffering"], "no")
        payload = b"".join(streamed.streaming_content).decode("utf-8")
        self.assertIn("черновик", payload)

    def test_panel_ui_is_served_when_the_flag_is_on(self):
        self.client.force_login(self.staff)
        page = self.client.get("/office/ai-panel-ui/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Открыть этот же чат в полной консоли")
        self.assertIn("frame-ancestors", page["Content-Security-Policy"])


class OfficeAiFlagFallbackTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("dsh-keep", password="secret", is_staff=True)
        self.project = ProjectRegistration.objects.create(number=9202, name="Старый мост", year=2026)
        self.workspace = ProjectWorkspace.objects.create(
            project=self.project,
            disk_path="/Projects/Beta",
            created_by=self.staff,
            dsh_ready=True,
            dsh_mount_token="c" * 32,
            dsh_cwd="/mnt/dsh-projects/" + ("c" * 32),
        )

    def test_disabled_opencode_bridge_falls_back_to_dsh_routes(self):
        url = "https://cloud.example/Projects/Beta/doc.docx"
        with override_settings(OFFICE_AI_OPENCODE_ENABLED=False, OFFICE_DSH_ENABLED=True):
            hidden = self.client.post(
                "/office/ai/resolve/",
                data=json.dumps({"document_urls": [url]}),
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + issue_user_token(self.staff),
            )
            self.assertEqual(hidden.status_code, 404)
            resolved = self.client.post(
                "/office/dsh/resolve/",
                data=json.dumps({"document_urls": [url]}),
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + issue_user_token(self.staff),
            )
            self.assertEqual(resolved.status_code, 200, resolved.content)
            self.assertTrue(resolved.json()["ok"])
            with self.assertRaises(OfficeAiError):
                resolve_office_document(self.staff, [url])

    def test_dsh_routes_stay_behind_their_own_flag(self):
        with override_settings(OFFICE_DSH_ENABLED=False):
            hidden = self.client.post(
                "/office/dsh/resolve/",
                data=json.dumps({"document_urls": ["https://cloud.example/Projects/Beta/doc.docx"]}),
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + issue_user_token(self.staff),
            )
            self.assertEqual(hidden.status_code, 404)


class OpenCodeClientContractTests(TestCase):
    def test_create_prompt_and_sse_delta(self):
        http = FakeHttp()
        client = OpenCodeClient("http://127.0.0.1:4100", "secret", http=http)
        self.assertEqual(client.create_session("/projects/Alpha", title="doc"), "ses-9")
        self.assertEqual(http.calls[0][2]["location"]["directory"], "/projects/Alpha")
        client.prompt("ses-9", "вопрос")
        self.assertEqual(http.calls[1][1], "http://127.0.0.1:4100/api/session/ses-9/prompt")
        events = list(client.iter_events("ses-9"))
        self.assertEqual(events[0]["data"]["delta"], "ok")
        self.assertIsNone(parse_sse_data(": heartbeat"))
