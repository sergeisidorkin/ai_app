import base64
import json
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from checklists_app.models import ProjectWorkspace
from core.dsh_session import DshSessionClient, DshSessionError, PageSnapshot, assistant_text_after
from nextcloud_app.workspace import create_basic_project_workspace_stream
from projects_app.models import ProjectRegistration
from projects_app.office_dsh import (
    OfficeDshError,
    _jwt_payload,
    issue_document_token,
    issue_user_token,
    refresh_turn,
    resolve_document,
    start_turn,
    turn_for_token,
)
from projects_app.office_dsh_models import OfficeDshTurn
from projects_app.office_dsh_mount import attach_project_workspace_to_dsh
from yandexdisk_app.workspace import WorkspaceResult


class FakeHttp:
    def __init__(self, page_records):
        self.posts = []
        self.page_records = page_records

    def get(self, url, params=None, allow_redirects=True, timeout=None):
        return SimpleNamespace(status_code=303)

    def post(self, url, json=None, timeout=None):
        self.posts.append(json)
        method = json["method"]
        if method == "session/create":
            value = {"sessionId": "sess-1"}
        elif method == "session/page":
            value = {"records": self.page_records}
        else:
            value = {"accepted": True}
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "type": "server-response",
                "rpcId": json["rpcId"],
                "result": {"ok": True, "value": value},
            },
        )


class FakeSession:
    def __init__(self, snapshot=None):
        self.cwds = []
        self.prompts = []
        self.cancelled = False
        self.snapshot = snapshot or PageSnapshot("ответ", "assistant/message", 4, True)

    def create(self, cwd, session_id=""):
        self.cwds.append(cwd)
        return "sess-1"

    def max_seq(self, session_id):
        return 2

    def prompt(self, session_id, text):
        self.prompts.append((session_id, text))
        return "req-1"

    def page(self, session_id, baseline_seq):
        return self.snapshot

    def cancel(self, session_id):
        self.cancelled = True


def _script(path: Path, body: str):
    path.write_text(body)
    path.chmod(0o755)


def _unsigned_jwt(payload):
    def encode(data):
        raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return encode({"alg": "HS256", "typ": "JWT"}) + "." + encode(payload) + ".sig"


class DshSessionContractTests(TestCase):
    def test_create_envelope_and_done_waits_for_the_last_assistant_message(self):
        records = [
            {
                "type": "event",
                "event": {
                    "type": "assistant/message",
                    "seq": 2,
                    "data": {"message": {"content": [{"type": "text", "text": "черновик"}]}},
                },
            },
            {"type": "event", "event": {"type": "tool/call", "seq": 3, "data": {}}},
        ]
        text, last_type, last_seq = assistant_text_after(records, 0)
        self.assertEqual(text, "черновик")
        self.assertEqual(last_type, "tool/call")
        self.assertEqual(last_seq, 3)

        http = FakeHttp(records)
        client = DshSessionClient(base_url="http://127.0.0.1:3080", http=http, token="launch")
        self.assertEqual(client.create("/mnt/dsh-projects/abc"), "sess-1")
        envelope = http.posts[0]
        self.assertEqual(envelope["type"], "client-request")
        self.assertEqual(envelope["method"], "session/create")
        self.assertEqual(envelope["payload"]["args"]["request"]["cwd"], "/mnt/dsh-projects/abc")
        running = client.page("sess-1", 0)
        self.assertFalse(running.done)

        done_http = FakeHttp([
            {
                "type": "event",
                "event": {
                    "type": "assistant/message",
                    "seq": 5,
                    "data": {"message": {"content": [{"type": "text", "text": "готово"}]}},
                },
            }
        ])
        done_client = DshSessionClient(base_url="http://127.0.0.1:3080", http=done_http, token="launch")
        done = done_client.page("sess-1", 1)
        self.assertTrue(done.done)
        self.assertEqual(done.text, "готово")


class OfficeDshBridgeTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        script = Path(self.tmp.name) / "ok.sh"
        _script(script, "#!/bin/sh\necho \"CONTAINER_CWD=/mnt/dsh-projects/$2\"\n")
        self.mount_settings = override_settings(
            OFFICE_DSH_MOUNT_SUDO=False,
            OFFICE_DSH_MOUNT_SCRIPT=str(script),
            OFFICE_DSH_ENV_FILE="",
        )
        self.mount_settings.enable()
        self.staff = User.objects.create_user("dsh-staff", password="secret", is_staff=True)
        self.other = User.objects.create_user("dsh-other", password="secret", is_staff=True)
        self.outsider = User.objects.create_user("dsh-outsider", password="secret", is_staff=False)
        self.project = ProjectRegistration.objects.create(number=9101, name="Мост", year=2026)
        self.other_project = ProjectRegistration.objects.create(number=9102, name="Чужой", year=2026)
        self.workspace = ProjectWorkspace.objects.create(
            project=self.project,
            disk_path="/Projects/Alpha",
            created_by=self.staff,
            dsh_ready=True,
            dsh_mount_token="a" * 32,
            dsh_cwd="/mnt/dsh-projects/" + ("a" * 32),
        )
        self.nested = ProjectWorkspace.objects.create(
            project=self.other_project,
            disk_path="/Projects/Alpha/secret",
            created_by=self.other,
            dsh_ready=True,
            dsh_mount_token="b" * 32,
            dsh_cwd="/mnt/dsh-projects/" + ("b" * 32),
        )
        self.old = ProjectWorkspace.objects.create(
            project=ProjectRegistration.objects.create(number=9103, name="Старое", year=2025),
            disk_path="/Projects/Legacy",
            created_by=self.staff,
        )

    def tearDown(self):
        self.mount_settings.disable()
        self.tmp.cleanup()

    def test_old_workspace_is_not_ready(self):
        self.assertFalse(self.old.dsh_ready)
        self.assertEqual(self.old.dsh_cwd, "")

    def test_path_outside_disk_path_is_rejected(self):
        with self.assertRaises(OfficeDshError) as caught:
            resolve_document(self.staff, ["https://cloud.example/remote.php/dav/files/owner/Other/doc.docx"])
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(
            caught.exception.message,
            "Документ не лежит в готовом рабочем пространстве проекта.",
        )
        self.assertNotIn("корня DSH", caught.exception.message)

    @patch(
        "projects_app.office_dsh._storage_path_for_file_id",
        return_value="/Projects/Alpha/09 Итоговый отчет/Новый документ.docx",
    )
    def test_nextcloud_file_id_url_maps_to_the_ready_workspace(self, lookup):
        resolved = resolve_document(self.staff, ["https://cloud.example/f/76394"])
        lookup.assert_called_with("76394")
        self.assertEqual(resolved["project_id"], self.project.pk)
        self.assertEqual(len(resolved["file_key"]), 64)

    @patch(
        "projects_app.office_dsh._storage_path_for_file_id",
        return_value="/Projects/Alpha/09 Итоговый отчет/Новый документ.docx",
    )
    def test_index_php_file_id_url_maps_to_the_ready_workspace(self, lookup):
        resolved = resolve_document(self.staff, ["https://cloud.example/index.php/f/76394"])
        lookup.assert_called_with("76394")
        self.assertEqual(resolved["project_id"], self.project.pk)

    def test_share_relative_path_maps_to_the_ready_workspace(self):
        resolved = resolve_document(
            self.staff,
            ["/Alpha/09 Итоговый отчет/Новый документ.docx"],
        )
        self.assertEqual(resolved["project_id"], self.project.pk)
        admin = resolve_document(
            self.staff,
            ["https://cloud.example/remote.php/dav/files/owner/Projects/Alpha/09 Итоговый отчет/Новый документ.docx"],
        )
        self.assertEqual(resolved["file_key"], admin["file_key"])
        personal = resolve_document(
            self.staff,
            ["https://cloud.example/remote.php/dav/files/ncstaff-12/Alpha/09 Итоговый отчет/Новый документ.docx"],
        )
        self.assertEqual(personal["project_id"], self.project.pk)
        self.assertEqual(personal["file_key"], admin["file_key"])

    def test_onlyoffice_open_url_uses_share_relative_filepath(self):
        url = (
            "https://cloud.example/apps/onlyoffice/76394"
            "?filePath=/Alpha/09 Итоговый отчет/Новый документ.docx&inframe=true"
        )
        with patch("projects_app.office_dsh._storage_path_for_file_id", return_value=""):
            resolved = resolve_document(self.staff, [url])
        self.assertEqual(resolved["project_id"], self.project.pk)

    def test_onlyoffice_download_url_needs_a_file_id(self):
        download = "https://cloud.example/apps/onlyoffice/download?doc=encrypted-hash"
        with self.assertRaises(OfficeDshError) as caught:
            resolve_document(self.staff, [download])
        self.assertEqual(caught.exception.status, 404)
        with patch(
            "projects_app.office_dsh._storage_path_for_file_id",
            return_value="/Projects/Alpha/doc.docx",
        ) as lookup:
            resolved = resolve_document(self.staff, [download, "76394"])
        lookup.assert_called_with("76394")
        self.assertEqual(resolved["project_id"], self.project.pk)

    @patch(
        "projects_app.office_dsh._storage_path_for_file_id",
        return_value="/Other/doc.docx",
    )
    def test_file_id_outside_ready_workspace_is_rejected(self, _lookup):
        with self.assertRaises(OfficeDshError) as caught:
            resolve_document(self.staff, ["/f/76394"])
        self.assertEqual(caught.exception.status, 404)
        self.assertNotIn("корня DSH", caught.exception.message)

    def test_live_plugin_payload_without_file_id_is_not_a_match(self):
        editor = (
            "https://office.imcmontanai.ru/10.0.0-30a598dbca82d5dbdb7f24f58718adb3/"
            "web-apps/apps/documenteditor/main/index.html"
            "?_dc=1&lang=ru&customer=ONLYOFFICE&type=desktop"
            "&frameEditorId=iframeEditor&parentOrigin=https://cloud.imcmontanai.ru&fileType=docx"
        )
        track = "https://cloud.example/apps/onlyoffice/track?doc=encrypted-hash"
        with self.assertRaises(OfficeDshError) as caught:
            resolve_document(self.staff, [track, editor])
        self.assertEqual(caught.exception.status, 404)
        self.assertNotIn("корня DSH", caught.exception.message)

    @patch(
        "projects_app.office_dsh._storage_path_for_file_id",
        return_value="/Projects/Alpha/09 Итоговый отчет/Новый документ.docx",
    )
    def test_plugin_payload_with_file_id_matches_the_ready_workspace(self, lookup):
        editor = (
            "https://office.imcmontanai.ru/10.0.0-30a598dbca82d5dbdb7f24f58718adb3/"
            "web-apps/apps/documenteditor/main/index.html"
            "?parentOrigin=https://cloud.imcmontanai.ru&fileType=docx"
        )
        token = _unsigned_jwt({"fileId": 76394, "filePath": "/Alpha/09 Итоговый отчет/Новый документ.docx", "action": "track"})
        track = "https://cloud.example/apps/onlyoffice/track?doc=" + token
        resolved = resolve_document(self.staff, [track, editor, "/f/76394"])
        lookup.assert_called_with("76394")
        self.assertEqual(resolved["project_id"], self.project.pk)
        self.assertEqual(len(resolved["file_key"]), 64)
        from_token = resolve_document(self.staff, [track, editor])
        self.assertEqual(from_token["project_id"], self.project.pk)
        self.assertEqual(from_token["file_key"], resolved["file_key"])

    def test_cyrillic_jwt_filepath_is_decoded_as_utf8(self):
        file_path = "/Alpha/Новый документ.docx"
        token = _unsigned_jwt({"fileId": 76394, "filePath": file_path, "action": "track"})
        payload = _jwt_payload(token)
        self.assertEqual(payload["filePath"], file_path)
        track = "https://cloud.example/apps/onlyoffice/track?doc=" + token
        with patch("projects_app.office_dsh._storage_path_for_file_id", return_value=""):
            resolved = resolve_document(self.staff, [track])
        admin = resolve_document(
            self.staff,
            ["https://cloud.example/remote.php/dav/files/owner/Projects/Alpha/Новый документ.docx"],
        )
        self.assertEqual(resolved["project_id"], self.project.pk)
        self.assertEqual(resolved["file_key"], admin["file_key"])

    def test_share_relative_nested_path_keeps_the_child_workspace(self):
        with patch("projects_app.office_dsh._storage_path_for_file_id", return_value=""):
            with self.assertRaises(OfficeDshError) as caught:
                resolve_document(self.staff, ["/Alpha/secret/doc.docx"])
            self.assertEqual(caught.exception.status, 403)
            resolved = resolve_document(self.other, ["/Alpha/secret/doc.docx"])
        self.assertEqual(resolved["project_id"], self.other_project.pk)

    def test_login_keeps_plugin_origin_and_opener(self):
        origin = "http://127.0.0.1:8092"
        response = self.client.get("/office/dsh/bootstrap/", {"origin": origin})
        self.assertEqual(response.status_code, 302)
        next_url = unquote(parse_qs(urlparse(response["Location"]).query)["next"][0])
        self.assertEqual(next_url, f"/office/dsh/bootstrap/?origin={origin}")
        self.assertEqual(response["Cross-Origin-Opener-Policy"], "unsafe-none")

        self.client.force_login(self.staff)
        with override_settings(OFFICE_DSH_PLUGIN_ORIGINS=[origin]):
            opened = self.client.get("/office/dsh/bootstrap/", {"origin": origin})
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened["Cross-Origin-Opener-Policy"], "unsafe-none")
        self.assertContains(opened, "office-dsh-user")
        self.assertContains(opened, "Закрыть")

    def test_signin_returns_to_plugin_bootstrap(self):
        origin = "http://127.0.0.1:8092"
        next_url = f"/office/dsh/bootstrap/?origin={origin}"
        page = self.client.get("/accounts/login/", {"next": next_url})
        self.assertContains(page, 'name="next"')
        self.assertContains(page, origin)
        self.assertContains(page, 'id="plugin-close"')
        plain = self.client.get("/accounts/login/")
        self.assertNotContains(plain, 'id="plugin-close"')
        logged_in = self.client.post(
            "/accounts/login/",
            {"username": "dsh-staff", "password": "secret", "next": next_url},
        )
        self.assertEqual(logged_in.status_code, 302)
        self.assertEqual(unquote(logged_in["Location"]), next_url)
        self.assertEqual(logged_in["Cross-Origin-Opener-Policy"], "unsafe-none")
        self.assertContains(page, "format=json")
        self.assertContains(page, "office-dsh-user")

    def test_bootstrap_json_returns_plugin_token(self):
        origin = "http://127.0.0.1:8092"
        self.client.force_login(self.staff)
        with override_settings(OFFICE_DSH_PLUGIN_ORIGINS=[origin]):
            opened = self.client.get(
                "/office/dsh/bootstrap/",
                {"origin": origin, "format": "json"},
            )
        self.assertEqual(opened.status_code, 200)
        payload = opened.json()
        self.assertEqual(payload["type"], "office-dsh-user")
        self.assertEqual(payload["origin"], origin)
        self.assertTrue(payload["token"])

    def test_non_staff_cannot_resolve_or_open_bootstrap(self):
        with self.assertRaises(OfficeDshError) as caught:
            resolve_document(self.outsider, ["https://cloud.example/Projects/Alpha/doc.docx"])
        self.assertEqual(caught.exception.status, 403)
        self.client.force_login(self.outsider)
        response = self.client.get(
            "/office/dsh/bootstrap/",
            {"origin": "https://office.imcmontanai.ru"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Закрыть", status_code=403)
        denied = self.client.post(
            "/office/dsh/resolve/",
            data=json.dumps({"document_urls": ["https://cloud.example/Projects/Alpha/doc.docx"]}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer " + issue_user_token(self.outsider),
        )
        self.assertEqual(denied.status_code, 401)

    def test_longer_foreign_workspace_is_not_replaced_by_the_parent(self):
        url = "https://cloud.example/remote.php/dav/files/owner/Projects/Alpha/secret/doc.docx"
        with self.assertRaises(OfficeDshError) as caught:
            resolve_document(self.staff, [url])
        self.assertEqual(caught.exception.status, 403)
        resolved = resolve_document(self.other, [url])
        self.assertEqual(resolved["project_id"], self.other_project.pk)

    def test_start_uses_only_the_token_workspace(self):
        parent_url = "https://cloud.example/remote.php/dav/files/owner/Projects/Alpha/doc.docx"
        resolved = resolve_document(self.staff, [parent_url])
        session = FakeSession()
        turn = start_turn(
            self.staff,
            self.workspace,
            resolved["file_key"],
            "Что в папке?",
            "фрагмент",
            "",
            client=session,
        )
        self.assertEqual(session.cwds, [self.workspace.dsh_cwd])
        self.assertNotIn(self.nested.dsh_cwd, session.cwds)
        foreign = issue_document_token(self.other, self.nested, resolved["file_key"])
        with self.assertRaises(OfficeDshError) as caught:
            turn_for_token(foreign, turn.pk)
        self.assertEqual(caught.exception.status, 404)

    def test_turn_remounts_before_opening_a_session(self):
        self.workspace.dsh_cwd = "/workspace"
        self.workspace.save(update_fields=["dsh_cwd"])
        session = FakeSession()
        start_turn(self.staff, self.workspace, "d" * 64, "вопрос", "", "", client=session)
        self.workspace.refresh_from_db()
        expected = "/mnt/dsh-projects/" + self.workspace.dsh_mount_token
        self.assertEqual(self.workspace.dsh_cwd, expected)
        self.assertEqual(session.cwds, [expected])

    def test_failed_remount_does_not_open_a_session(self):
        script = Path(self.tmp.name) / "fail.sh"
        _script(script, "#!/bin/sh\necho 'davfs refused' >&2\nexit 1\n")
        session = FakeSession()
        with override_settings(OFFICE_DSH_MOUNT_SCRIPT=str(script)):
            with self.assertRaises(OfficeDshError) as caught:
                start_turn(self.staff, self.workspace, "e" * 64, "вопрос", "", "", client=session)
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(session.cwds, [])
        self.assertFalse(OfficeDshTurn.objects.filter(status=OfficeDshTurn.STATUS_RUNNING).exists())
        self.workspace.refresh_from_db()
        self.assertTrue(self.workspace.dsh_ready)
        self.assertEqual(self.workspace.dsh_cwd, "/mnt/dsh-projects/" + ("a" * 32))

    def test_second_turn_waits_until_the_running_one_finishes(self):
        start_turn(self.staff, self.workspace, "f" * 64, "первый", "", "", client=FakeSession())
        second = FakeSession()
        with self.assertRaises(OfficeDshError) as caught:
            start_turn(self.staff, self.workspace, "f" * 64, "второй", "", "", client=second)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(second.cwds, [])
        self.assertEqual(OfficeDshTurn.objects.filter(status=OfficeDshTurn.STATUS_RUNNING).count(), 1)

    def test_dsh_failure_releases_the_running_turn(self):
        class DownSession(FakeSession):
            def prompt(self, session_id, text):
                raise DshSessionError("DSH недоступен: соединение прервано или истекло время ожидания.")

        with self.assertRaises(OfficeDshError):
            start_turn(self.staff, self.workspace, "g" * 64, "вопрос", "", "", client=DownSession())
        self.assertFalse(OfficeDshTurn.objects.filter(status=OfficeDshTurn.STATUS_RUNNING).exists())
        turn = OfficeDshTurn.objects.get()
        self.assertEqual(turn.status, OfficeDshTurn.STATUS_ERROR)
        again = start_turn(self.staff, self.workspace, "g" * 64, "ещё раз", "", "", client=FakeSession())
        self.assertEqual(again.status, OfficeDshTurn.STATUS_RUNNING)

    def test_poll_transport_error_marks_the_turn_failed(self):
        turn = start_turn(self.staff, self.workspace, "h" * 64, "вопрос", "", "", client=FakeSession())

        class DownHttp:
            def get(self, *args, **kwargs):
                raise requests.Timeout("timed out")

            def post(self, *args, **kwargs):
                raise requests.ConnectionError("down")

        client = DshSessionClient(base_url="http://127.0.0.1:3080", http=DownHttp(), token="launch")
        updated = refresh_turn(turn, client=client)
        self.assertEqual(updated.status, OfficeDshTurn.STATUS_ERROR)
        self.assertIn("недоступен", updated.error)

    @patch("projects_app.office_dsh.DshSessionClient", FakeSession)
    def test_http_turn_returns_the_polled_answer(self):
        token = issue_document_token(self.staff, self.workspace, "c" * 64)
        started = self.client.post(
            "/office/dsh/turns/",
            data=json.dumps({"prompt": "Сократи", "selection": "длинный текст", "preset": "shorten"}),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer " + token,
        )
        self.assertEqual(started.status_code, 200, started.content)
        turn_id = started.json()["turn_id"]
        polled = self.client.get(
            f"/office/dsh/turns/{turn_id}/",
            HTTP_AUTHORIZATION="Bearer " + token,
        )
        self.assertEqual(polled.status_code, 200)
        self.assertEqual(polled.json()["status"], "done")
        self.assertEqual(polled.json()["answer"], "ответ")


class OfficeDshMountTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.staff = User.objects.create_user("mount-staff", password="secret", is_staff=True)
        self.project = ProjectRegistration.objects.create(number=9104, name="Монтирование", year=2026)

    def tearDown(self):
        self.tmp.cleanup()

    def test_failed_mount_does_not_mark_the_workspace_ready(self):
        script = Path(self.tmp.name) / "fail.sh"
        _script(script, "#!/bin/sh\necho 'davfs refused' >&2\nexit 1\n")
        workspace = ProjectWorkspace.objects.create(
            project=self.project,
            disk_path="/Projects/Mount",
            created_by=self.staff,
        )
        with override_settings(
            OFFICE_DSH_MOUNT_SUDO=False,
            OFFICE_DSH_MOUNT_SCRIPT=str(script),
            OFFICE_DSH_ENV_FILE="",
        ):
            result = attach_project_workspace_to_dsh(workspace)
        workspace.refresh_from_db()
        self.assertFalse(result.ok)
        self.assertIn("davfs refused", result.message)
        self.assertFalse(workspace.dsh_ready)
        self.assertEqual(workspace.dsh_cwd, "")

    def test_successful_mount_stores_the_container_cwd(self):
        script = Path(self.tmp.name) / "ok.sh"
        _script(script, "#!/bin/sh\necho \"CONTAINER_CWD=/mnt/dsh-projects/$2\"\n")
        workspace = ProjectWorkspace.objects.create(
            project=self.project,
            disk_path="/Projects/Mount",
            created_by=self.staff,
        )
        with override_settings(
            OFFICE_DSH_MOUNT_SUDO=False,
            OFFICE_DSH_MOUNT_SCRIPT=str(script),
            OFFICE_DSH_ENV_FILE="",
        ):
            result = attach_project_workspace_to_dsh(workspace)
        workspace.refresh_from_db()
        self.assertTrue(result.ok)
        self.assertTrue(workspace.dsh_ready)
        self.assertEqual(workspace.dsh_cwd, "/mnt/dsh-projects/" + workspace.dsh_mount_token)

    @patch("nextcloud_app.workspace.get_nextcloud_root_path", return_value="/cloud")
    @patch("nextcloud_app.workspace._confirmed_project_performer_users", return_value=[])
    @patch("nextcloud_app.workspace._project_permission_editor_employees")
    @patch("nextcloud_app.workspace._resolve_project_manager_employee")
    @patch("nextcloud_app.workspace._ensure_nextcloud_link_for_user")
    def test_workspace_stream_reports_mount_failure_without_marking_ready(
        self, link, manager, editors, performers, root
    ):
        manager.return_value = SimpleNamespace(
            pk=7,
            user=self.staff,
            user_id=self.staff.pk,
            patronymic="",
        )
        editors.return_value = [manager.return_value]
        link.return_value = SimpleNamespace(nextcloud_user_id="nc-1")
        script = Path(self.tmp.name) / "fail-stream.sh"
        _script(script, "#!/bin/sh\necho 'davfs refused' >&2\nexit 1\n")
        client = SimpleNamespace(
            is_configured=True,
            username="owner",
            ensure_folder=lambda owner, path: path,
            ensure_user_share=lambda *args, **kwargs: None,
            build_files_url=lambda path: "https://cloud.example" + path,
        )
        with override_settings(
            OFFICE_DSH_MOUNT_SUDO=False,
            OFFICE_DSH_MOUNT_SCRIPT=str(script),
            OFFICE_DSH_ENV_FILE="",
        ):
            events = list(create_basic_project_workspace_stream(self.staff, self.project, client=client))
        result = events[-1]
        self.assertIsInstance(result, WorkspaceResult)
        self.assertFalse(result.ok)
        self.assertIn("Папка в облаке создана, но корень DSH не смонтирован", result.message)
        workspace = ProjectWorkspace.objects.get(project=self.project)
        self.assertFalse(workspace.dsh_ready)
        self.assertTrue(workspace.disk_path)
