import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from checklists_app.models import ProjectWorkspace
from core.opencode_client import (
    OpenCodeClient,
    OpenCodeClientError,
    OpenCodeSessionMissing,
    parse_sse_data,
    session_is_busy,
)
from nextcloud_app.models import OnlyOfficeOpenDocument
from projects_app.models import ProjectRegistration
from projects_app.office_ai import (
    OfficeAiError,
    ensure_office_chat_session,
    live_context_path,
    office_model_catalog,
    refresh_turn,
    resolve_office_document,
    start_turn,
    stream_turn,
    write_user_live_context,
)
from projects_app.office_ai_models import OfficeAiChat, OfficeAiTurn
from projects_app.office_dsh import issue_document_token, issue_user_token, resolve_document


class FakeOpenCode:
    def __init__(self, events=None, answer=""):
        self.directories = []
        self.prompts = []
        self.calls = []
        self.interrupted = False
        self.events = events or [
            {"type": "session.text.delta", "data": {"sessionID": "ses-1", "delta": "черновик"}},
            {"type": "session.execution.succeeded", "data": {"sessionID": "ses-1"}},
        ]
        self.answer = answer

    def create_session(self, directory, title=""):
        self.directories.append(directory)
        return "ses-1"

    def ensure_session_model(self, session_id):
        self.calls.append(("ensure_model", session_id))

    def open_event_stream(self):
        self.calls.append("open")
        return self

    def prompt(self, session_id, text):
        self.calls.append("prompt")
        self.prompts.append((session_id, text))

    def iter_events(self, session_id, response=None):
        self.calls.append("iter")
        yield from self.events

    def close(self):
        return None

    def latest_assistant_text(self, session_id):
        if getattr(self, "latest_error", False):
            raise OpenCodeClientError("answer unavailable")
        return self.answer

    def interrupt(self, session_id):
        self.interrupted = True

    def get_session(self, session_id):
        self.calls.append(("get_session", session_id))
        if getattr(self, "busy", False):
            return {"id": session_id, "time": {"busy": 20, "idle": 10}, "outcome": ""}
        return {
            "id": session_id,
            "time": {"busy": 10, "idle": 20},
            "outcome": getattr(self, "outcome", "succeeded"),
        }


class FakeHttp:
    def __init__(self):
        self.calls = []

    def request(self, method, url, json=None, auth=None, timeout=None):
        self.calls.append((method, url, json, auth))
        if url.endswith("/api/session"):
            body = {"data": {"id": "ses-9"}}
        elif url.endswith("/api/model/default"):
            body = {
                "data": {
                    "id": "openrouter/qwen/qwen3.5-27b",
                    "providerID": "corporate-gateway",
                }
            }
        elif url.endswith("/api/model"):
            body = {
                "data": [
                    {
                        "id": "openrouter/qwen/qwen3.5-27b",
                        "name": "Qwen3.5 27B",
                        "providerID": "corporate-gateway",
                        "enabled": True,
                        "status": "active",
                        "variants": [{"id": "none"}, {"id": "thinking"}],
                        "settings": {"apiKey": "secret-should-not-leak"},
                    },
                    {
                        "id": "openrouter/disabled",
                        "name": "Hidden",
                        "providerID": "corporate-gateway",
                        "enabled": False,
                        "status": "active",
                    },
                ]
            }
        elif url.endswith("/api/session/ses-9"):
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
        self.assertEqual(resolved["project_folder"], "Alpha")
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
        self.assertEqual(client.prompts, [])
        self.assertEqual(turn.chat.opencode_session_id, "ses-1")
        self.assertIn(("ensure_model", "ses-1"), client.calls)
        "".join(stream_turn(turn, client=client))
        self.assertIn("/home/opencode/live-context/" + file_key + ".md", client.prompts[0][1])
        self.assertIn("```office-js", client.prompts[0][1])
        self.assertIn("Api.CreateTable", client.prompts[0][1])
        self.assertIn("Api.CreateChart", client.prompts[0][1])
        self.assertIn("нельзя перезаписывать на диске", client.prompts[0][1])
        self.assertIn("nextcloud_nc_webdav_create_docx", client.prompts[0][1])
        self.assertIn("nextcloud_nc_webdav_append_docx", client.prompts[0][1])
        self.assertIn("рецензирование от имени IMC Montan AI", client.prompts[0][1])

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

    def test_stream_forwards_reasoning_and_tool_status(self):
        client = FakeOpenCode(
            events=[
                {"type": "session.execution.started", "data": {"sessionID": "ses-1"}},
                {"type": "session.reasoning.delta", "data": {"sessionID": "ses-1", "delta": "смотрю документ"}},
                {"type": "session.tool.input.started", "data": {"sessionID": "ses-1", "name": "read"}},
                {"type": "session.text.delta", "data": {"sessionID": "ses-1", "delta": "рассказ про зонт"}},
                {"type": "session.execution.succeeded", "data": {"sessionID": "ses-1"}},
            ]
        )
        turn = start_turn(
            self.staff,
            self.workspace,
            "9" * 64,
            "Опиши документ",
            "",
            "",
            "абзац",
            client=client,
        )
        body = "".join(stream_turn(turn, client=client))
        self.assertIn('"type": "reasoning"', body)
        self.assertIn("смотрю документ", body)
        self.assertIn("Консоль вызывает инструмент read.", body)
        self.assertIn("рассказ про зонт", body)
        turn.refresh_from_db()
        self.assertEqual(turn.status, "done")
        self.assertEqual(turn.answer, "рассказ про зонт")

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
        self.assertEqual(streamed["Content-Type"], "text/event-stream; charset=utf-8")
        self.assertEqual(streamed["X-Accel-Buffering"], "no")
        payload = b"".join(streamed.streaming_content).decode("utf-8")
        self.assertIn("черновик", payload)

    def test_panel_ui_is_served_when_the_flag_is_on(self):
        self.client.force_login(self.staff)
        page = self.client.get("/office/ai-panel-ui/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'aria-label="Открыть этот же чат в полной консоли"')
        self.assertContains(page, 'href="/ai-console/?next=%2F"')
        self.assertNotContains(page, ">Открыть этот же чат в полной консоли<")
        self.assertContains(page, "projects_app/vendor/marked.umd.js")
        self.assertContains(page, "office-ai-user")
        self.assertContains(page, "svg[hidden]")
        self.assertContains(page, 'rows="2"')
        self.assertContains(page, "border-radius: 8px")
        self.assertContains(page, "padding: 10px 8px 8px")
        self.assertContains(page, "padding: 0 0 0 6px")
        self.assertContains(page, "Поиск моделей")
        self.assertContains(page, 'id="model-btn"')
        self.assertContains(page, 'id="model-effort-label"')
        self.assertContains(page, "width: max-content")
        self.assertContains(page, "background: transparent; color: #171717")
        self.assertContains(page, "IMC Montan AI")
        self.assertContains(page, 'id="project-title"')
        self.assertNotContains(page, "<h1>IMC Montan AI</h1>")
        self.assertContains(page, "Задайте IMC Montan AI какой-нибудь вопрос")
        self.assertNotContains(page, "Спросите что угодно")
        self.assertContains(page, ".model-btn #model-effort-label { color: #525252; flex: 0 0 auto; }")
        self.assertContains(page, "width: 28px; height: 28px")
        self.assertContains(page, "width: 16px; height: 16px")
        self.assertContains(page, 'd="M13 3H3V13H13V3Z"')
        self.assertContains(page, 'd="M8 12.5V3.5M11.5 7L8 3.5L4.5 7"')
        self.assertContains(page, 'd="M4.5 9.5L8 6.5L11.5 9.5"')
        self.assertContains(page, "background: #a0a0a0; color: #fff")
        self.assertContains(page, ".icon-btn.ready, .icon-btn.stop { background: #333; color: #fff; }")
        self.assertContains(page, "projects_app/office_ai_icons.js")
        self.assertContains(page, "20261222k")
        self.assertContains(page, ".thinking-chevron { width: 14px; height: 14px; display: inline-flex; color: #a3a3a3; opacity: 0;")
        self.assertContains(page, ".thinking-toggle:hover .thinking-chevron, .thinking.open .thinking-chevron { opacity: 1; }")
        self.assertContains(page, "border-left: 1.5px solid #d4d4d8; color: #737373;")
        self.assertNotContains(page, 'content: " ▾"')
        panel_js = (Path(__file__).resolve().parents[1] / "projects_app" / "static" / "projects_app" / "office_ai_panel.js").read_text(encoding="utf-8")
        self.assertIn("button.disabled = state.busy;", panel_js)
        self.assertIn("function displayModelName(item)", panel_js)
        self.assertIn("JSON.parse(text)", panel_js)
        self.assertIn("Консоль вернула не JSON.", panel_js)
        self.assertNotIn("return response.json().then(function (payload) {", panel_js)
        self.assertIn("function setProjectFolder(name)", panel_js)
        self.assertIn("setProjectFolder(payload.project_folder);", panel_js)
        self.assertIn("function formatThoughtDuration(ms)", panel_js)
        self.assertIn('d="M4.5 6.5L8 9.5L11.5 6.5"', panel_js)
        self.assertIn("function setThinkingOpen(current, open)", panel_js)
        self.assertIn('thinking.className = "thinking";', panel_js)
        self.assertIn('setAttribute("aria-expanded", "false")', panel_js)
        self.assertNotIn('thinking.className = "thinking open"', panel_js)
        self.assertIn("function officeMacros(text)", panel_js)
        self.assertIn('askParent("apply-macro"', panel_js)
        self.assertIn('function macroAuthor() {\n    return "IMC Montan AI";\n  }', panel_js)
        self.assertNotIn("thinking.open = false", panel_js)
        self.assertIn("if (!models || !models.length) return false;", panel_js)
        self.assertIn("function awaitModel()", panel_js)
        self.assertIn("if (!pending) return Promise.resolve();", panel_js)
        self.assertNotIn("(state.modelChain || Promise.resolve()) !== pending", panel_js)
        self.assertIn("state.desiredModel !== request", panel_js)
        self.assertIn("function current() { return generation === state.generation; }", panel_js)
        self.assertIn("signal: abort ? abort.signal : undefined", panel_js)
        self.assertNotIn("state.cancelled = false", panel_js)
        self.assertNotIn("button.disabled = state.busy || !state.models.length;", panel_js)
        icons = (Path(__file__).resolve().parents[1] / "projects_app" / "static" / "projects_app" / "office_ai_icons.js").read_text(encoding="utf-8")
        self.assertIn("M35.6638 9.91965", icons)
        self.assertNotIn("M35.4 26.5c-1.1 1.9-7.6 6.4-15.4 6.4", icons)
        self.assertContains(page, 'aria-label="Усилие"')
        self.assertContains(page, ".model-option .effort")
        self.assertContains(page, ".model-effort button:hover { color: #171717; background: #f4f4f5; }")
        self.assertNotContains(page, "caret")
        self.assertNotContains(page, 'class="chevron" aria-hidden="true">▾')
        self.assertEqual(page["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors", page["Content-Security-Policy"])
        self.assertNotContains(page, "Подключить")

    def test_bootstrap_accepts_the_iframe_origin(self):
        self.client.force_login(self.staff)
        opened = self.client.get(
            "/office/ai/bootstrap/",
            {"origin": "https://imcmontanai.ru", "format": "json"},
        )
        self.assertEqual(opened.status_code, 200, opened.content)
        self.assertEqual(opened.json()["origin"], "https://imcmontanai.ru")
        self.assertTrue(opened.json()["token"])
        denied = self.client.get(
            "/office/ai/bootstrap/",
            {"origin": "https://evil.example", "format": "json"},
        )
        self.assertEqual(denied.status_code, 403)

    def test_first_turn_starts_console_before_live_snapshot(self):
        file_key = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )["file_key"]
        order = []
        fake = FakeOpenCode()

        def fake_client(user):
            order.append("console")
            return fake

        real_write = write_user_live_context

        def wrapped_write(*args, **kwargs):
            order.append("write")
            return real_write(*args, **kwargs)

        with patch("projects_app.office_ai.client_for_user", side_effect=fake_client), patch(
            "projects_app.office_ai.write_user_live_context",
            side_effect=wrapped_write,
        ):
            start_turn(self.staff, self.workspace, file_key, "Вопрос", "", "", "текст")
        self.assertEqual(order[:2], ["console", "write"])

    @patch("projects_app.office_ai.client_for_user", side_effect=OfficeAiError("консоль недоступна", 503))
    def test_console_startup_failure_does_not_leave_a_running_turn(self, _client):
        file_key = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )["file_key"]
        with self.assertRaises(OfficeAiError):
            start_turn(self.staff, self.workspace, file_key, "Вопрос", "", "", "текст")
        self.assertFalse(OfficeAiTurn.objects.filter(status=OfficeAiTurn.STATUS_RUNNING).exists())
        retry = start_turn(
            self.staff,
            self.workspace,
            file_key,
            "Вопрос",
            "",
            "",
            "текст",
            client=FakeOpenCode(),
        )
        self.assertEqual(retry.status, OfficeAiTurn.STATUS_RUNNING)

    def test_stream_subscribes_before_prompt(self):
        client = FakeOpenCode()
        turn = start_turn(
            self.staff,
            self.workspace,
            "e" * 64,
            "Сократи",
            "",
            "",
            "абзац",
            client=client,
        )
        self.assertEqual(client.prompts, [])
        "".join(stream_turn(turn, client=client))
        self.assertEqual(
            [item for item in client.calls if item in {"open", "prompt", "iter"}][:3],
            ["open", "prompt", "iter"],
        )

    def test_failed_execution_is_saved_as_error(self):
        client = FakeOpenCode(
            events=[
                {"type": "session.text.delta", "data": {"sessionID": "ses-1", "delta": "часть"}},
                {
                    "type": "session.execution.failed",
                    "data": {"sessionID": "ses-1", "error": "provider"},
                },
            ]
        )
        turn = start_turn(
            self.staff,
            self.workspace,
            "f" * 64,
            "Проверь",
            "",
            "",
            "абзац",
            client=client,
        )
        body = "".join(stream_turn(turn, client=client))
        turn.refresh_from_db()
        self.assertEqual(turn.status, OfficeAiTurn.STATUS_ERROR)
        self.assertEqual(turn.error, "provider")
        self.assertIn('"type": "error"', body)
        self.assertNotIn('"type": "done"', body)

    def test_failed_turn_does_not_reuse_the_previous_answer(self):
        client = FakeOpenCode(
            events=[
                {
                    "type": "session.execution.failed",
                    "data": {
                        "sessionID": "ses-1",
                        "error": "Model unavailable: corporate-gateway/openrouter/qwen/qwen3.5-27b",
                    },
                },
            ],
            answer="pong",
        )
        turn = start_turn(
            self.staff,
            self.workspace,
            "a" * 64,
            "Перескажи документ",
            "",
            "",
            "абзац",
            client=client,
        )
        body = "".join(stream_turn(turn, client=client))
        turn.refresh_from_db()
        self.assertEqual(turn.status, OfficeAiTurn.STATUS_ERROR)
        self.assertEqual(turn.answer, "")
        self.assertNotIn("pong", body)

    def test_idle_console_releases_a_turn_left_running_after_stream_drop(self):
        client = FakeOpenCode(answer="Файл создан.")
        client.busy = True
        turn = start_turn(
            self.staff,
            self.workspace,
            "b" * 64,
            "создай файл",
            "",
            "",
            "абзац",
            client=client,
        )
        turn.prompt_sent = True
        turn.save(update_fields=["prompt_sent", "updated_at"])
        stream = stream_turn(turn, client=client)
        next(stream)
        stream.close()
        turn.refresh_from_db()
        self.assertEqual(turn.status, OfficeAiTurn.STATUS_RUNNING)
        with self.assertRaises(OfficeAiError) as raised:
            start_turn(
                self.staff,
                self.workspace,
                "b" * 64,
                "продолжай",
                "",
                "",
                "абзац",
                client=client,
            )
        self.assertEqual(raised.exception.status, 409)
        client.busy = False
        recovered = refresh_turn(turn, client=client)
        self.assertEqual(recovered.status, OfficeAiTurn.STATUS_DONE)
        self.assertEqual(recovered.answer, "Файл создан.")
        retry = start_turn(
            self.staff,
            self.workspace,
            "b" * 64,
            "продолжай",
            "",
            "",
            "абзац",
            client=client,
        )
        self.assertEqual(retry.status, OfficeAiTurn.STATUS_RUNNING)

    def test_reconnected_stream_keeps_the_full_assistant_answer(self):
        client = FakeOpenCode(
            events=[
                {"type": "session.text.delta", "data": {"sessionID": "ses-1", "delta": "создан."}},
                {"type": "session.execution.succeeded", "data": {"sessionID": "ses-1"}},
            ],
            answer="Файл создан.",
        )
        client.busy = True
        turn = start_turn(
            self.staff,
            self.workspace,
            "d" * 64,
            "создай файл",
            "",
            "",
            "абзац",
            client=client,
        )
        turn.prompt_sent = True
        turn.answer = "Файл "
        turn.save(update_fields=["prompt_sent", "answer", "updated_at"])
        body = "".join(stream_turn(turn, client=client))
        turn.refresh_from_db()
        self.assertEqual(turn.status, OfficeAiTurn.STATUS_DONE)
        self.assertEqual(turn.answer, "Файл создан.")
        self.assertIn("Файл создан.", body)
        self.assertNotIn('"answer": "создан."', body)

    def test_refresh_waits_when_finished_answer_cannot_be_read(self):
        client = FakeOpenCode(answer="Файл создан.")
        client.latest_error = True
        turn = start_turn(
            self.staff,
            self.workspace,
            "e" * 64,
            "создай файл",
            "",
            "",
            "абзац",
            client=client,
        )
        turn.prompt_sent = True
        turn.save(update_fields=["prompt_sent", "updated_at"])
        recovered = refresh_turn(turn, client=client)
        self.assertEqual(recovered.status, OfficeAiTurn.STATUS_RUNNING)
        self.assertEqual(recovered.answer, "")

    def test_reconnected_stream_stays_running_when_full_answer_cannot_be_read(self):
        client = FakeOpenCode(
            events=[
                {"type": "session.text.delta", "data": {"sessionID": "ses-1", "delta": "создан."}},
                {"type": "session.execution.succeeded", "data": {"sessionID": "ses-1"}},
            ],
            answer="Файл создан.",
        )
        client.busy = True
        client.latest_error = True
        turn = start_turn(
            self.staff,
            self.workspace,
            "f" * 64,
            "создай файл",
            "",
            "",
            "абзац",
            client=client,
        )
        turn.prompt_sent = True
        turn.answer = "Файл "
        turn.save(update_fields=["prompt_sent", "answer", "updated_at"])
        body = "".join(stream_turn(turn, client=client))
        turn.refresh_from_db()
        self.assertEqual(turn.status, OfficeAiTurn.STATUS_RUNNING)
        self.assertEqual(turn.answer, "Файл ")
        self.assertNotIn('"type": "done"', body)

    @patch("projects_app.office_ai.client_for_user")
    @patch("projects_app.office_ai_views.refresh_turn")
    def test_http_turn_refresh_returns_finished_answer(self, refresh, client_for_user):
        client = FakeOpenCode(answer="Файл создан.")
        client_for_user.return_value = client
        token = issue_document_token(self.staff, self.workspace, "c" * 64)
        turn = start_turn(
            self.staff,
            self.workspace,
            "c" * 64,
            "создай файл",
            "",
            "",
            "абзац",
            client=client,
        )
        turn.prompt_sent = True
        turn.save(update_fields=["prompt_sent", "updated_at"])

        def finish(row, client=None):
            row.status = OfficeAiTurn.STATUS_DONE
            row.answer = "Файл создан."
            row.save(update_fields=["status", "answer", "updated_at"])
            return row

        refresh.side_effect = finish
        response = self.client.get(
            f"/office/ai/turns/{turn.pk}/",
            HTTP_AUTHORIZATION="Bearer " + token,
        )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["answer"], "Файл создан.")

    def test_panel_ready_starts_the_personal_console(self):
        resolved = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )
        token = issue_document_token(self.staff, self.workspace, resolved["file_key"])
        with patch("projects_app.office_ai_views.prepare_office_console") as prepare:
            prepare.return_value = {
                "session_id": "ses-panel",
                "console_url": "/ai-console/?next=/%3Fsession%3Dses-panel",
            }
            response = self.client.post(
                "/office/ai/ready/",
                data="{}",
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + token,
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["session_id"], "ses-panel")
        self.assertIn("/ai-console/?", response.json()["console_url"])
        prepare.assert_called_once()

    def test_missing_opencode_session_is_recreated(self):
        file_key = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )["file_key"]
        chat = OfficeAiChat.objects.create(
            workspace=self.workspace,
            user=self.staff,
            file_key=file_key,
            opencode_session_id="ses-missing",
        )

        class StaleSessionClient:
            def __init__(self):
                self.created = []
                self.ensured = []

            def get_session(self, session_id):
                if session_id == "ses-missing":
                    raise OpenCodeSessionMissing(session_id)
                return {
                    "id": session_id,
                    "model": {"id": "openrouter/qwen/qwen3.5-27b", "providerID": "corporate-gateway"},
                }

            def create_session(self, directory, title=""):
                self.created.append((directory, title))
                return "ses-new"

            def ensure_session_model(self, session_id):
                self.ensured.append(session_id)

        client = StaleSessionClient()
        restored = ensure_office_chat_session(
            self.staff,
            self.workspace,
            file_key,
            client=client,
            chat=chat,
        )
        chat.refresh_from_db()
        self.assertEqual(restored.opencode_session_id, "ses-new")
        self.assertEqual(chat.opencode_session_id, "ses-new")
        self.assertTrue(client.created[0][0].startswith("/projects/"))
        self.assertIn("Мост AI", client.created[0][0])
        self.assertEqual(client.ensured, ["ses-new"])

    def test_ready_returns_json_when_the_console_call_fails(self):
        resolved = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )
        token = issue_document_token(self.staff, self.workspace, resolved["file_key"])

        class DownClient:
            def get_session(self, session_id):
                raise OpenCodeClientError("Персональная консоль OpenCode недоступна.")

            def create_session(self, directory, title=""):
                raise OpenCodeClientError("Персональная консоль OpenCode недоступна.")

            def ensure_session_model(self, session_id):
                raise OpenCodeClientError("Персональная консоль OpenCode недоступна.")

        with patch("projects_app.office_ai.client_for_user", return_value=DownClient()):
            response = self.client.post(
                "/office/ai/ready/",
                data="{}",
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + token,
            )
        self.assertEqual(response.status_code, 502, response.content)
        self.assertEqual(response["Content-Type"].split(";")[0], "application/json")
        payload = response.json()
        self.assertFalse(payload["ok"])
        self.assertIn("недоступна", payload["error"])
        self.assertNotIn(b"<!doctype", response.content.lower())

    def test_panel_models_come_from_the_personal_console(self):
        resolved = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )
        token = issue_document_token(self.staff, self.workspace, resolved["file_key"])
        with patch("projects_app.office_ai_views.office_model_catalog") as catalog:
            catalog.return_value = {
                "session_id": "ses-panel",
                "current": {
                    "id": "openrouter/qwen/qwen3.5-27b",
                    "providerID": "corporate-gateway",
                    "name": "Qwen3.5 27B",
                    "variant": "none",
                    "variants": ["none", "thinking"],
                },
                "models": [
                    {
                        "id": "openrouter/qwen/qwen3.5-27b",
                        "name": "Qwen3.5 27B",
                        "providerID": "corporate-gateway",
                        "providerName": "Corporate gateway",
                        "variants": ["none", "thinking"],
                    }
                ],
            }
            response = self.client.post(
                "/office/ai/models/",
                data="{}",
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + token,
            )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["current"]["name"], "Qwen3.5 27B")
        self.assertEqual(payload["models"][0]["providerName"], "Corporate gateway")
        self.assertNotIn("settings", json.dumps(payload))
        catalog.assert_called_once()

    def test_panel_can_switch_the_answer_model(self):
        resolved = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )
        token = issue_document_token(self.staff, self.workspace, resolved["file_key"])
        with patch("projects_app.office_ai_views.office_select_model") as select:
            select.return_value = {
                "session_id": "ses-panel",
                "current": {
                    "id": "openrouter/qwen/qwen3.5-27b",
                    "providerID": "corporate-gateway",
                    "name": "Qwen3.5 27B",
                    "variant": "thinking",
                    "variants": ["none", "thinking"],
                },
            }
            response = self.client.post(
                "/office/ai/models/select/",
                data=json.dumps(
                    {
                        "id": "openrouter/qwen/qwen3.5-27b",
                        "providerID": "corporate-gateway",
                        "variant": "thinking",
                    }
                ),
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + token,
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["current"]["variant"], "thinking")
        select.assert_called_once()

    def test_model_catalog_does_not_restart_a_running_console(self):
        file_key = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )["file_key"]

        class CatalogClient:
            def __init__(self):
                self.ensure_flags = []

            def ensure_session_model(self, session_id):
                return None

            def create_session(self, directory, title=""):
                return "ses-panel"

            def list_models(self):
                return [
                    {
                        "id": "openrouter/qwen/qwen3.5-27b",
                        "name": "Qwen3.5 27B",
                        "providerID": "corporate-gateway",
                        "providerName": "Corporate gateway",
                        "variants": ["none", "thinking"],
                    }
                ]

            def get_session(self, session_id):
                return {
                    "id": session_id,
                    "model": {
                        "id": "openrouter/qwen/qwen3.5-27b",
                        "providerID": "corporate-gateway",
                        "variant": "default",
                    },
                }

        fake = CatalogClient()
        with patch("projects_app.office_ai.client_for_user", return_value=fake) as client_for_user:
            catalog = office_model_catalog(self.staff, self.workspace, file_key)
        self.assertEqual(catalog["current"]["name"], "Qwen3.5 27B")
        client_for_user.assert_called_once_with(self.staff, ensure=False)

    def test_empty_model_catalog_is_an_error(self):
        file_key = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )["file_key"]

        class EmptyCatalogClient:
            def ensure_session_model(self, session_id):
                return None

            def create_session(self, directory, title=""):
                return "ses-panel"

            def list_models(self):
                return []

            def get_session(self, session_id):
                return {
                    "id": session_id,
                    "model": {
                        "id": "openrouter/deepseek/deepseek-v4.1-flash-1214",
                        "providerID": "corporate-gateway",
                    },
                }

        from projects_app import office_ai as office_ai_module

        office_ai_module._MODEL_LIST_CACHE.clear()
        with patch("projects_app.office_ai.client_for_user", return_value=EmptyCatalogClient()):
            with self.assertRaises(OfficeAiError):
                office_model_catalog(self.staff, self.workspace, file_key)

    def test_heartbeat_renews_the_open_document_lock(self):
        resolved = resolve_document(
            self.staff,
            ["https://cloud.example/Projects/Alpha/report.docx"],
        )
        row = OnlyOfficeOpenDocument.objects.get(file_key=resolved["file_key"])
        OnlyOfficeOpenDocument.objects.filter(pk=row.pk).update(
            expires_at=timezone.now() + timedelta(seconds=20)
        )
        token = issue_document_token(self.staff, self.workspace, resolved["file_key"])
        response = self.client.post(
            "/office/ai/heartbeat/",
            data="{}",
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer " + token,
        )
        self.assertEqual(response.status_code, 200, response.content)
        row.refresh_from_db()
        self.assertGreater(row.expires_at, timezone.now() + timedelta(minutes=10))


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
        self.assertEqual(http.calls[1][1], "http://127.0.0.1:4100/api/session/ses-9")
        self.assertEqual(http.calls[2][1], "http://127.0.0.1:4100/api/model/default")
        self.assertEqual(
            http.calls[3][2]["model"],
            {"id": "openrouter/qwen/qwen3.5-27b", "providerID": "corporate-gateway"},
        )
        client.prompt("ses-9", "вопрос")
        self.assertEqual(http.calls[4][1], "http://127.0.0.1:4100/api/session/ses-9/prompt")
        events = list(client.iter_events("ses-9"))
        self.assertEqual(events[0]["data"]["delta"], "ok")
        self.assertIsNone(parse_sse_data(": heartbeat"))
        self.assertTrue(session_is_busy({"time": {"busy": 20, "idle": 10}}))
        self.assertFalse(session_is_busy({"time": {"busy": 10, "idle": 20}, "outcome": "succeeded"}))

    def test_sse_keeps_utf8_when_requests_defaults_to_latin1(self):
        payload = 'data: {"type":"session.text.delta","data":{"sessionID":"ses-9","delta":"В документе"}}'

        class LatinStream:
            status_code = 200
            encoding = "ISO-8859-1"
            headers = {"Content-Type": "text/event-stream"}

            def iter_lines(self, decode_unicode=False):
                raw = payload.encode("utf-8")
                yield raw.decode(self.encoding) if decode_unicode else raw
                done = b'data: {"type":"session.execution.succeeded","data":{"sessionID":"ses-9"}}'
                yield done.decode(self.encoding) if decode_unicode else done

            def close(self):
                return None

        client = OpenCodeClient("http://127.0.0.1:4100", "secret", http=FakeHttp())
        events = list(client.iter_events("ses-9", LatinStream()))
        self.assertEqual(events[0]["data"]["delta"], "В документе")

    def test_assistant_text_skips_reasoning_parts(self):
        from core.opencode_client import _message_text

        text = _message_text(
            {
                "content": [
                    {"type": "reasoning", "text": "The user is asking me to reply with pong."},
                    {"type": "text", "text": "pong"},
                ]
            }
        )
        self.assertEqual(text, "pong")

    def test_list_models_keeps_public_fields_only(self):
        http = FakeHttp()
        client = OpenCodeClient("http://127.0.0.1:4100", "secret", http=http)
        models = client.list_models()
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0]["name"], "Qwen3.5 27B")
        self.assertEqual(models[0]["providerName"], "Corporate gateway")
        self.assertEqual(models[0]["variants"], ["none", "thinking"])
        self.assertNotIn("settings", models[0])
        self.assertNotIn("secret-should-not-leak", json.dumps(models))

    def test_missing_session_get_is_reported_as_missing(self):
        class MissingHttp(FakeHttp):
            def request(self, method, url, json=None, auth=None, timeout=None):
                self.calls.append((method, url, json, auth))
                body = {"_tag": "SessionNotFoundError", "message": "Session not found"}
                return type(
                    "Resp",
                    (),
                    {"status_code": 404, "content": b"{}", "json": lambda self: body},
                )()

        client = OpenCodeClient("http://127.0.0.1:4100", "secret", http=MissingHttp())
        with self.assertRaises(OpenCodeSessionMissing):
            client.get_session("ses-gone")
