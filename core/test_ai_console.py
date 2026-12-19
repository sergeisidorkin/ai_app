import base64
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings

from core.ai_console.crypto import encrypt_secret
from core.ai_console.views import safe_next_path
from core.ai_console.projects import allowed_project_descriptors, projects_digest
from core.ai_console.tickets import dumps_console_cookie
from core.models import PersonalAiConsole
from policy_app.models import ADMIN_GROUP, EXPERT_GROUP
from users_app.models import Employee

User = get_user_model()
TEST_FERNET_KEY = Fernet.generate_key().decode("ascii")

CONSOLE_SETTINGS = {
    "AI_CONSOLE_FERNET_KEY": TEST_FERNET_KEY,
    "AI_CONSOLE_ALLOW_DERIVED_FERNET": False,
    "AI_CONSOLE_AUTO_PROVISION_STAFF": False,
    "AI_CONSOLE_CTL_SUDO": False,
    "AI_CONSOLE_COOKIE_DOMAIN": "",
    "AI_CONSOLE_COOKIE_SECURE": False,
    "AI_CONSOLE_PUBLIC_URL": "https://ai.example.test",
    "AI_CONSOLE_APP_URL": "https://app.example.test",
}


def _staff(username):
    return User.objects.create_user(
        username=username,
        email=username,
        password="Secret123!",
        is_staff=True,
        is_active=True,
    )


def _console(user, slot, password, key="sk-virtual-test"):
    return PersonalAiConsole.objects.create(
        user=user,
        slot=slot,
        enabled=True,
        opencode_password_encrypted=encrypt_secret(password),
        litellm_virtual_key_encrypted=encrypt_secret(key),
    )


@override_settings(**CONSOLE_SETTINGS)
class PersonalAiConsoleAuthTests(TestCase):
    def setUp(self):
        self.user_a = _staff("console-a@example.com")
        self.user_b = _staff("console-b@example.com")
        self.console_a = _console(self.user_a, 2, "password-a")
        self.console_b = _console(self.user_b, 7, "password-b")

    def _auth(self, user, extra=None):
        client = Client()
        cookie = dumps_console_cookie(user_id=user.pk, session_expires_at=4102444800)
        headers = {"HTTP_X_AI_CONSOLE_INTERNAL": "1"}
        if extra:
            headers.update(extra)
        client.cookies["ai_console_session"] = cookie
        return client.get("/_internal/ai-console/auth/", **headers)

    def _mark_mounts_current(self, console, user):
        console.mounted_projects_digest = projects_digest(allowed_project_descriptors(user))
        console.save(update_fields=["mounted_projects_digest"])

    @patch("core.ai_console.views.container_is_running", return_value=True)
    @patch("core.ai_console.views.touch_console")
    def test_auth_request_returns_only_own_port_and_password(self, _touch, _running):
        self._mark_mounts_current(self.console_a, self.user_a)
        self._mark_mounts_current(self.console_b, self.user_b)
        response_a = self._auth(
            self.user_a,
            extra={"HTTP_X_UPSTREAM_PORT": "4107", "HTTP_X_UPSTREAM_AUTH": "Basic forged"},
        )
        response_b = self._auth(self.user_b)

        self.assertEqual(response_a.status_code, 200)
        self.assertEqual(response_a["X-Upstream-Port"], "4102")
        expected_a = "Basic " + base64.b64encode(b"opencode:password-a").decode("ascii")
        self.assertEqual(response_a["X-Upstream-Auth"], expected_a)
        self.assertNotIn("password-b", response_a["X-Upstream-Auth"])
        self.assertEqual(response_b.status_code, 200)
        self.assertEqual(response_b["X-Upstream-Port"], "4107")
        expected_b = "Basic " + base64.b64encode(b"opencode:password-b").decode("ascii")
        self.assertEqual(response_b["X-Upstream-Auth"], expected_b)

    @patch("core.ai_console.views.container_is_running", return_value=True)
    def test_auth_request_rejects_missing_internal_header(self, _running):
        client = Client()
        client.cookies["ai_console_session"] = dumps_console_cookie(
            user_id=self.user_a.pk, session_expires_at=4102444800
        )
        response = client.get("/_internal/ai-console/auth/")
        self.assertEqual(response.status_code, 401)
        self.assertFalse(response.has_header("X-Upstream-Port"))

    @patch("core.ai_console.service.stop_container")
    @patch("core.ai_console.service.LiteLLMClient")
    def test_inactive_user_loses_console_access(self, client_cls, stop_container):
        client_cls.return_value.is_configured.return_value = True
        self.user_a.is_active = False
        self.user_a.save(update_fields=["is_active"])

        stop_container.assert_called_with(self.user_a.pk)
        client_cls.return_value.block_key.assert_called()

        response = self._auth(self.user_a)
        self.assertEqual(response.status_code, 401)
        self.assertFalse(response.has_header("X-Upstream-Auth"))

    @patch("core.ai_console.views.container_is_running", return_value=False)
    def test_asleep_container_returns_403(self, _running):
        response = self._auth(self.user_a)
        self.assertEqual(response.status_code, 403)

    @patch("core.ai_console.views.container_is_running", return_value=True)
    def test_stale_project_mounts_return_403(self, _running):
        self.console_a.mounted_projects_digest = "stale"
        self.console_a.save(update_fields=["mounted_projects_digest"])
        response = self._auth(self.user_a)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.has_header("X-Upstream-Port"))


@override_settings(**CONSOLE_SETTINGS)
class PersonalAiConsoleProjectFilterTests(TestCase):
    def test_allowed_projects_follow_user_can_use_workspace(self):
        from checklists_app.models import ProjectWorkspace
        from policy_app.models import Product
        from projects_app.models import ProjectRegistration

        user = _staff("console-projects@example.com")
        other = _staff("console-other@example.com")
        product = Product.objects.create(
            short_name="DD",
            name_en="Due Diligence",
            name_ru="ДД",
            consulting_type="Горный",
            service_category="Аудит",
            service_subtype="Аудит соответствия стандартам",
        )
        own = ProjectRegistration.objects.create(
            number=9101, type=product, name="Свой проект", year=2026
        )
        foreign = ProjectRegistration.objects.create(
            number=9102, type=product, name="Чужой проект", year=2026
        )
        ProjectWorkspace.objects.create(
            project=own,
            disk_path="/IMCM/03 Проекты/own",
            created_by=user,
        )
        ProjectWorkspace.objects.create(
            project=foreign,
            disk_path="/IMCM/03 Проекты/foreign",
            created_by=other,
        )

        allowed = allowed_project_descriptors(user)
        ids = {item["id"] for item in allowed}
        self.assertEqual(ids, {own.pk})
        self.assertTrue(all(item["disk_path"].startswith("/") for item in allowed))
        self.assertNotIn(foreign.pk, ids)


@override_settings(**CONSOLE_SETTINGS)
class PersonalAiConsoleMenuTests(TestCase):
    def test_admin_keeps_service_dsh_and_opens_personal_console(self):
        admin = _staff("console-admin@example.com")
        group, _ = __import__("django.contrib.auth.models", fromlist=["Group"]).Group.objects.get_or_create(
            name=ADMIN_GROUP
        )
        admin.groups.add(group)
        Employee.objects.create(user=admin, role=ADMIN_GROUP)
        PersonalAiConsole.objects.create(user=admin, slot=3, enabled=True)
        client = Client()
        client.force_login(admin)
        with override_settings(DSH_BASE_URL="http://127.0.0.1:3080", DSH_LAUNCH_URL_FILE=""):
            response = client.get("/")
        content = response.content.decode("utf-8")
        self.assertIn('href="/ai-console/"', content)
        self.assertIn("Консоль ИИ", content)
        self.assertIn('href="/dsh/"', content)
        self.assertIn("Служебный DSH", content)

    def test_expert_with_enabled_console_sees_personal_item(self):
        user = _staff("console-expert@example.com")
        group, _ = __import__("django.contrib.auth.models", fromlist=["Group"]).Group.objects.get_or_create(
            name=EXPERT_GROUP
        )
        user.groups.add(group)
        Employee.objects.create(user=user, role=EXPERT_GROUP)
        PersonalAiConsole.objects.create(user=user, slot=4, enabled=True)
        client = Client()
        client.force_login(user)
        response = client.get("/")
        self.assertContains(response, 'href="/ai-console/"')
        self.assertContains(response, "Консоль ИИ")
        self.assertNotContains(response, "Служебный DSH")


@override_settings(**CONSOLE_SETTINGS)
class PersonalAiConsoleWakePageTests(TestCase):
    def test_wake_page_quotes_next_path(self):
        user = _staff("console-wake@example.com")
        _console(user, 5, "password-wake")
        client = Client()
        client.force_login(user)
        with patch("core.ai_console.views.container_is_running", return_value=False):
            response = client.get("/ai-console/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'var nextPath = "/";')
        self.assertNotContains(response, "var nextPath = /;")

    @patch("core.ai_console.views.issue_handoff_nonce", return_value="nonce")
    @patch("core.ai_console.views.container_is_running", return_value=True)
    def test_running_console_with_stale_mounts_shows_wake_page(self, _running, _nonce):
        user = _staff("console-stale@example.com")
        console = _console(user, 6, "password-stale")
        console.mounted_projects_digest = "stale"
        console.save(update_fields=["mounted_projects_digest"])
        client = Client()
        client.force_login(user)
        response = client.get("/ai-console/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Запускаем вашу персональную консоль ИИ")
        _nonce.assert_not_called()


class AiConsoleNextPathTests(SimpleTestCase):
    def test_rejects_protocol_relative_and_absolute_urls(self):
        self.assertEqual(safe_next_path("/session"), "/session")
        self.assertEqual(safe_next_path("//evil.example"), "/")
        self.assertEqual(safe_next_path("https://evil.example/"), "/")
        self.assertEqual(safe_next_path("\\\\evil"), "/")


class AiConsoleDeployFilesTests(SimpleTestCase):
    root = Path(__file__).resolve().parents[1]

    def test_nginx_example_uses_auth_request_and_loopback_upstream(self):
        text = (self.root / "deploy" / "opencode" / "nginx-ai.example.conf").read_text(encoding="utf-8")
        self.assertIn("auth_request /_internal/auth;", text)
        self.assertIn("proxy_pass http://127.0.0.1:$ai_upstream_port;", text)
        self.assertIn("X-Ai-Console-Internal", text)
        self.assertIn("/_internal/ai-console/auth/", text)
        self.assertIn("error_page 401 = @ai_console_login;", text)
        self.assertIn("error_page 403 = @ai_console_wake;", text)
        self.assertNotIn("error_page 503", text)
        self.assertNotIn("docker.sock", text)

    def test_deploy_copies_nginx_example_and_does_not_reload_nginx(self):
        workflow = (self.root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("nginx-ai.example.conf", workflow)
        self.assertIn("Deploy does not reload nginx", workflow)
        self.assertNotIn("systemctl reload nginx", workflow)
        sync = (self.root / "deploy" / "opencode" / "sync-opencode.sh").read_text(encoding="utf-8")
        self.assertIn("nginx-ai.example.conf", sync)

    def test_ctl_lists_drafts_and_rejects_path_escape(self):
        ctl = self.root / "deploy" / "opencode" / "opencode-ctl.sh"
        env = {
            **dict(**{k: v for k, v in __import__("os").environ.items()}),
            "OPENCODE_CTL_DRY_RUN": "1",
            "OPENCODE_ROOT": str(self.root / "deploy" / "opencode"),
        }
        listed = subprocess.run(
            ["bash", str(ctl), "list-drafts", "7"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(listed.stdout.strip(), "[]")
        bad = subprocess.run(
            ["bash", str(ctl), "read-draft", "7", "../secret"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertNotEqual(bad.returncode, 0)

    def test_read_draft_refuses_symlink(self):
        helper = self.root / "deploy" / "opencode" / "read-draft.py"
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            drafts = root / "drafts"
            drafts.mkdir()
            (drafts / "note.txt").write_text("draft-body\n", encoding="utf-8")
            secret = root / "secret.txt"
            secret.write_text("host-secret\n", encoding="utf-8")
            (drafts / "escape.txt").symlink_to(secret)
            ok = subprocess.run(
                ["python3", str(helper), str(drafts), "note.txt"],
                check=False,
                capture_output=True,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(ok.stdout, b"draft-body\n")
            bad = subprocess.run(
                ["python3", str(helper), str(drafts), "escape.txt"],
                check=False,
                capture_output=True,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertNotIn(b"host-secret", bad.stdout)
