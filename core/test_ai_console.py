import base64
import importlib.util
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, SimpleTestCase, TestCase, override_settings

from core.ai_console.crypto import decrypt_secret, encrypt_secret
from core.ai_console.service import (
    AiConsoleError,
    ensure_console_running,
    refresh_local_console_gateway_keys,
    reissue_console_key,
    restore_console_access,
    sync_console_budget,
)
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
    "LITELLM_BASE_URL": "http://127.0.0.1:4000",
    "LITELLM_MASTER_KEY": "sk-master-test",
    "AI_CONSOLE_MCP_RESTORE": False,
    "AI_CONSOLE_CTL_SCRIPT": "/nonexistent/opencode-ctl-test.sh",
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

    @patch("core.ai_console.views.container_is_ready", return_value=True)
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

    @patch("core.ai_console.views.container_is_ready", return_value=True)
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

    @patch("core.ai_console.views.container_is_ready", return_value=False)
    def test_asleep_container_returns_403(self, _running):
        response = self._auth(self.user_a)
        self.assertEqual(response.status_code, 403)

    @patch("core.ai_console.views.container_is_ready", return_value=False)
    def test_stale_image_returns_403(self, _ready):
        self._mark_mounts_current(self.console_a, self.user_a)
        response = self._auth(self.user_a)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.has_header("X-Upstream-Port"))

    @patch("core.ai_console.views.container_is_ready", return_value=True)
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
        with patch("core.ai_console.views.container_is_ready", return_value=False):
            response = client.get("/ai-console/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'var nextPath = "/";')
        self.assertNotContains(response, "var nextPath = /;")

    @patch("core.ai_console.views.issue_handoff_nonce", return_value="nonce")
    @patch("core.ai_console.views.container_is_ready", return_value=True)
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


@override_settings(**CONSOLE_SETTINGS)
class PersonalAiConsoleImageRefreshTests(TestCase):
    @patch("core.ai_console.service.touch_console")
    @patch("core.ai_console.service.sync_mounts")
    @patch("core.ai_console.service.ensure_container")
    @patch("core.ai_console.service.container_is_ready", return_value=False)
    def test_wake_recreates_console_started_from_an_older_image(
        self, _ready, ensure_container, sync_mounts, _touch
    ):
        user = _staff("console-image@example.com")
        console = _console(user, 4, "password-image")
        result = ensure_console_running(user)
        self.assertEqual(result.pk, console.pk)
        ensure_container.assert_called_once()
        sync_mounts.assert_not_called()

    @patch("core.ai_console.service.touch_console")
    @patch("core.ai_console.service.sync_mounts")
    @patch("core.ai_console.service.ensure_container")
    @patch("core.ai_console.service.container_is_ready", return_value=True)
    def test_wake_keeps_console_already_on_the_current_image(
        self, _ready, ensure_container, sync_mounts, _touch
    ):
        user = _staff("console-current@example.com")
        _console(user, 9, "password-current")
        ensure_console_running(user)
        sync_mounts.assert_called_once()
        ensure_container.assert_not_called()

    @patch("core.ai_console.service.touch_console")
    @patch("core.ai_console.service.sync_mounts")
    @patch("core.ai_console.service.ensure_container")
    @patch("core.ai_console.service.container_is_ready", return_value=True)
    @patch("core.ai_console.service.console_mounts_are_current", return_value=True)
    def test_wake_skips_mount_sync_when_console_and_projects_are_current(
        self, _current, _ready, ensure_container, sync_mounts, _touch
    ):
        user = _staff("console-skip-sync@example.com")
        _console(user, 10, "password-skip")
        ensure_console_running(user)
        sync_mounts.assert_not_called()
        ensure_container.assert_not_called()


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
        self.assertIn("branding/", sync)
        self.assertIn("brand-proxy.py", sync)

    def test_container_serves_branded_ui_without_patching_opencode(self):
        dockerfile = (self.root / "deploy" / "opencode" / "Dockerfile").read_text(encoding="utf-8")
        entrypoint = (self.root / "deploy" / "opencode" / "docker-entrypoint.sh").read_text(encoding="utf-8")
        overlay = (self.root / "deploy" / "opencode" / "branding" / "overlay.js").read_text(encoding="utf-8")
        self.assertIn("opencode-brand-proxy", dockerfile)
        self.assertIn("/usr/local/share/opencode-brand", dockerfile)
        self.assertIn("OPENCODE_INTERNAL_PORT", entrypoint)
        self.assertIn("opencode-brand-proxy", entrypoint)
        self.assertIn("IMC Montan AI", overlay)
        self.assertNotIn("imc-opencode-wordmark-cover", overlay)
        self.assertTrue((self.root / "deploy" / "opencode" / "branding" / "favicon-32.png").is_file())
        self.assertTrue((self.root / "deploy" / "opencode" / "branding" / "favicon.svg").is_file())

    def test_deploy_creates_publish_network_and_keeps_llm_internal(self):
        workflow = (self.root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("docker network create --internal opencode-llm", workflow)
        self.assertIn("opencode-publish", workflow)
        self.assertIn("enable_ip_masquerade=false", workflow)
        self.assertIn("enable_icc=false", workflow)
        self.assertIn("com.docker.network.bridge.name=br-opencode-pub", workflow)
        self.assertIn("opencode-publish-firewall.service", workflow)
        self.assertNotIn("docker network create --internal opencode-publish", workflow)
        self.assertNotIn("docker network rm opencode-llm", workflow)
        ctl = (self.root / "deploy" / "opencode" / "opencode-ctl.sh").read_text(encoding="utf-8")
        self.assertIn('PUBLISH_NETWORK="${OPENCODE_PUBLISH_NETWORK:-opencode-publish}"', ctl)
        self.assertIn('--network "$PUBLISH_NETWORK"', ctl)
        self.assertIn('--add-host "cloud.imcmontanai.ru:host-gateway"', ctl)
        self.assertIn('docker network connect "$NETWORK_NAME" "$name"', ctl)
        self.assertIn('-p "127.0.0.1:${port}:${CONTAINER_PORT}"', ctl)
        self.assertIn('http://127.0.0.1:${port}/api/info', ctl)
        self.assertIn("opencode-publish outbound firewall is missing", ctl)
        self.assertIn("set-internet", ctl)
        self.assertIn("OPENCODE_INTERNET", ctl)
        self.assertNotIn('--network "$NETWORK_NAME"', ctl)
        firewall = (self.root / "deploy" / "opencode" / "opencode-publish-firewall.sh").read_text(encoding="utf-8")
        self.assertIn("OPENCODE-PUB-FWD", firewall)
        self.assertIn("RELATED,ESTABLISHED", firewall)
        self.assertIn("-j DROP", firewall)
        self.assertIn("-p tcp --dport 443 -j RETURN", firewall)
        self.assertIn("apply-user", firewall)
        self.assertIn("MASQUERADE", firewall)
        self.assertIn("opencode-u-", firewall)
        self.assertIn("skipping internet restore for stopped console", firewall)
        self.assertIn('apply_user_internet "$user_id" off || true', firewall)
        self.assertNotIn('valid_publish_ip "$ip" || fail "console $user_id has no publish address"', firewall)
        self.assertNotIn("docker network rm opencode-llm", firewall)
        self.assertNotIn("/opt/dsh", firewall)
        self.assertIn("clear_user_internet", ctl)
        stop_fn = ctl[ctl.index("cmd_stop()"):ctl.index("cmd_status()")]
        self.assertLess(stop_fn.index('clear_user_internet "$1"'), stop_fn.index('docker rm -f "$name"'))
        start_fn = ctl[ctl.index("start_container()"):ctl.index("valid_internet_flag()")]
        self.assertLess(start_fn.index('clear_user_internet "$user_id"'), start_fn.index('docker rm -f "$name"'))
        sync = (self.root / "deploy" / "opencode" / "sync-opencode.sh").read_text(encoding="utf-8")
        self.assertIn("opencode-publish-firewall.sh", sync)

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

    def test_docs_use_admin_instead_of_django_shell(self):
        text = (self.root / "docs" / "ai-console.md").read_text(encoding="utf-8")
        self.assertIn("check_ai_console", text)
        self.assertIn("Django Admin", text)
        self.assertNotIn("Django shell", text)


def _superuser(username):
    return User.objects.create_superuser(
        username=username,
        email=username,
        password="Secret123!",
    )


class _FakeLiteLLM:
    def __init__(self):
        self.generated = []
        self.updated = []
        self.blocked = []
        self.unblocked = []
        self.deleted = []
        self.info_calls = []

    def is_configured(self):
        return True

    def generate_user_key(self, user, **kwargs):
        self.generated.append(
            (user.pk, kwargs.get("max_budget"), kwargs.get("key_alias"), kwargs.get("models"))
        )
        return {"key": f"sk-virtual-new-{user.pk}"}

    def update_key(self, key, **kwargs):
        self.updated.append((key, kwargs.get("max_budget"), kwargs.get("models")))
        return {"ok": True}

    def block_key(self, key):
        self.blocked.append(key)
        return {"blocked": True}

    def unblock_key(self, key):
        self.unblocked.append(key)
        return {"blocked": False}

    def delete_key(self, key):
        self.deleted.append(key)
        return {"deleted": True}

    def key_info(self, key):
        self.info_calls.append(key)
        return {"info": {"spend": 1.25, "max_budget": 25, "blocked": False}}

    def health(self):
        return True


@override_settings(**CONSOLE_SETTINGS)
class PersonalAiConsoleAdminTests(TestCase):
    def setUp(self):
        self.admin_user = _superuser("console-admin@example.com")
        self.staff = _staff("console-pilot@example.com")
        self.console = _console(self.staff, 8, "password-pilot", key="sk-virtual-pilot")
        self.client = Client()
        self.client.force_login(self.admin_user)
        self.fake = _FakeLiteLLM()

    def _patches(self):
        return (
            patch("core.ai_console.service.LiteLLMClient", return_value=self.fake),
            patch(
                "core.ai_console.service.container_status",
                return_value={"state": "running", "mem_mb": 412, "uptime_sec": 90},
            ),
            patch("core.ai_console.service.stop_container"),
        )

    def test_staff_cannot_open_console_admin(self):
        staff_client = Client()
        staff_client.force_login(self.staff)
        response = staff_client.get("/admin/core/personalaiconsole/")
        self.assertIn(response.status_code, (302, 403))

    def test_change_page_shows_spend_and_hides_secrets(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2]:
            response = self.client.get(f"/admin/core/personalaiconsole/{self.console.pk}/change/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1.25 / 25 USD")
        self.assertContains(response, "running")
        self.assertContains(response, "412")
        self.assertContains(response, "Выход моделей в интернет")
        self.assertFalse(self.console.internet_enabled)
        self.assertNotContains(response, "sk-virtual-pilot")
        self.assertNotContains(response, "password-pilot")
        self.assertNotContains(response, "sk-master-test")

    def test_budget_change_syncs_litellm(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2]:
            response = self.client.post(
                f"/admin/core/personalaiconsole/{self.console.pk}/change/",
                {
                    "enabled": "on",
                    "monthly_budget_usd": "12.50",
                    "_save": "Save",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.console.refresh_from_db()
        self.assertEqual(str(self.console.monthly_budget_usd), "12.50")
        self.assertIn(("sk-virtual-pilot", 12.5, None), self.fake.updated)

    def test_stop_action_stops_container(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2] as stop_container:
            response = self.client.post(
                "/admin/core/personalaiconsole/",
                {
                    "action": "stop_selected_consoles",
                    "_selected_action": [str(self.console.pk)],
                },
            )
        self.assertEqual(response.status_code, 302)
        stop_container.assert_called_with(self.staff.pk)

    def test_reissue_action_replaces_key_without_showing_it(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2] as stop_container:
            response = self.client.post(
                "/admin/core/personalaiconsole/",
                {
                    "action": "reissue_selected_keys",
                    "_selected_action": [str(self.console.pk)],
                },
                follow=True,
            )
        self.assertEqual(response.status_code, 200)
        self.console.refresh_from_db()
        self.assertEqual(decrypt_secret(self.console.litellm_virtual_key_encrypted), "sk-virtual-new-%s" % self.staff.pk)
        self.assertIn("sk-virtual-pilot", self.fake.deleted)
        stop_container.assert_called_with(self.staff.pk)
        self.assertNotContains(response, "sk-virtual-new-%s" % self.staff.pk)
        self.assertNotContains(response, "sk-virtual-pilot")

    def test_add_console_allocates_slot_and_issues_key(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2]:
            response = self.client.post(
                "/admin/core/personalaiconsole/add/",
                {
                    "user": str(self.admin_user.pk),
                    "enabled": "on",
                    "monthly_budget_usd": "25.00",
                    "_save": "Save",
                },
            )
        self.assertEqual(response.status_code, 302)
        created = PersonalAiConsole.objects.get(user=self.admin_user)
        self.assertTrue(created.enabled)
        self.assertEqual(created.slot, 0)
        self.assertTrue(created.litellm_virtual_key_encrypted)
        self.assertEqual(self.fake.generated[0][0], self.admin_user.pk)

    def test_sync_console_budget_updates_existing_key(self):
        self.console.monthly_budget_usd = 18
        with patch("core.ai_console.service.LiteLLMClient", return_value=self.fake):
            sync_console_budget(self.console)
        self.assertEqual(self.fake.updated, [("sk-virtual-pilot", 18.0, None)])

    def test_reissue_console_key_blocks_when_delete_fails(self):
        from core.litellm_client import LiteLLMError

        def _delete(key):
            raise LiteLLMError("delete failed")

        self.fake.delete_key = _delete
        with (
            patch("core.ai_console.service.LiteLLMClient", return_value=self.fake),
            patch("core.ai_console.service.stop_container"),
        ):
            reissue_console_key(self.console)
        self.assertIn("sk-virtual-pilot", self.fake.blocked)

    def test_admin_save_does_not_unblock_inactive_user(self):
        patches = self._patches()
        with patches[0], patches[1], patches[2]:
            self.staff.is_active = False
            self.staff.save(update_fields=["is_active"])
            self.fake.unblocked.clear()
            response = self.client.post(
                f"/admin/core/personalaiconsole/{self.console.pk}/change/",
                {
                    "enabled": "on",
                    "monthly_budget_usd": "12.50",
                    "_save": "Save",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.fake.unblocked, [])
        self.assertIn("sk-virtual-pilot", self.fake.blocked)

    def test_restore_console_access_skips_inactive_user(self):
        self.staff.is_active = False
        self.staff.save(update_fields=["is_active"])
        with patch("core.ai_console.service.LiteLLMClient", return_value=self.fake):
            restore_console_access(self.console)
        self.assertEqual(self.fake.unblocked, [])
        self.assertEqual(self.fake.generated, [])

    def test_reissue_keeps_old_key_when_revocation_fails(self):
        from core.litellm_client import LiteLLMError

        def _fail(key):
            raise LiteLLMError("revoke failed")

        self.fake.delete_key = _fail
        self.fake.block_key = _fail
        with (
            patch("core.ai_console.service.LiteLLMClient", return_value=self.fake),
            patch("core.ai_console.service.stop_container"),
        ):
            with self.assertRaises(AiConsoleError):
                reissue_console_key(self.console)
        self.console.refresh_from_db()
        self.assertEqual(decrypt_secret(self.console.litellm_virtual_key_encrypted), "sk-virtual-pilot")
        self.assertEqual(self.fake.generated[0][0], self.staff.pk)

    def test_reissue_does_not_revoke_old_key_when_issuance_fails(self):
        from core.litellm_client import LiteLLMError

        def _generate(user, **kwargs):
            raise LiteLLMError("generate failed")

        self.fake.generate_user_key = _generate
        with (
            patch("core.ai_console.service.LiteLLMClient", return_value=self.fake),
            patch("core.ai_console.service.stop_container"),
        ):
            with self.assertRaises(AiConsoleError):
                reissue_console_key(self.console)
        self.console.refresh_from_db()
        self.assertEqual(decrypt_secret(self.console.litellm_virtual_key_encrypted), "sk-virtual-pilot")
        self.assertEqual(self.fake.deleted, [])
        self.assertEqual(self.fake.blocked, [])


@override_settings(
    **{
        **CONSOLE_SETTINGS,
        "AI_CONSOLE_CTL_SCRIPT": str(
            Path(__file__).resolve().parents[1] / "deploy" / "opencode" / "opencode-ctl.sh"
        ),
    },
)
class CheckAiConsoleCommandTests(TestCase):
    def test_reports_spend_and_container_without_secrets(self):
        user = _staff("console-check@example.com")
        _console(user, 9, "password-check", key="sk-virtual-check")
        fake = _FakeLiteLLM()
        out = StringIO()
        with (
            patch("core.management.commands.check_ai_console.LiteLLMClient", return_value=fake),
            patch("core.ai_console.service.LiteLLMClient", return_value=fake),
            patch(
                "core.ai_console.service.container_status",
                return_value={"state": "exited", "mem_mb": 0, "uptime_sec": 0},
            ),
        ):
            call_command("check_ai_console", stdout=out)
        text = out.getvalue()
        self.assertIn("litellm: ok", text)
        self.assertIn("spend=1.25/25", text)
        self.assertIn("container=exited", text)
        self.assertIn("check_ai_console: ok", text)
        self.assertNotIn("sk-virtual-check", text)
        self.assertNotIn("password-check", text)
        self.assertNotIn("sk-master-test", text)

    def test_missing_console_for_user_fails(self):
        fake = _FakeLiteLLM()
        with (
            patch("core.management.commands.check_ai_console.LiteLLMClient", return_value=fake),
            patch("core.ai_console.service.LiteLLMClient", return_value=fake),
        ):
            with self.assertRaises(CommandError):
                call_command("check_ai_console", user_ids=[999999], stdout=StringIO())


def _load_brand_proxy():
    path = Path(__file__).resolve().parents[1] / "deploy" / "opencode" / "brand-proxy.py"
    spec = importlib.util.spec_from_file_location("opencode_brand_proxy", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class OpenCodeBrandProxyTests(SimpleTestCase):
    root = Path(__file__).resolve().parents[1]

    def test_rewrite_html_brands_opencode_shell_without_head(self):
        proxy = _load_brand_proxy()
        html = (
            "<!doctype html><html lang=\"en\">"
            "<link rel=\"icon\" href=\"icons/favicon-32.png\">"
            "<meta name=\"apple-mobile-web-app-title\" content=\"OpenCode\">"
            "<title>OpenCode</title>"
            "<script id=\"page\" type=\"application/json\">{\"build\":\"abc\"}</script>"
            "</html>"
        )
        branded = proxy.rewrite_html(html, "IMC Montan AI")
        self.assertIn("<title>IMC Montan AI</title>", branded)
        self.assertIn('content="IMC Montan AI"', branded)
        self.assertIn('href="/imc-brand/favicon-32.png"', branded)
        self.assertIn('<script src="/imc-brand/overlay.js"></script></html>', branded)
        self.assertIn('{"build":"abc"}', branded)

    def test_proxy_rewrites_ui_and_forwards_api(self):
        branding = self.root / "deploy" / "opencode" / "branding"
        favicon = (branding / "favicon-32.png").read_bytes()
        upstream_port = _free_port()
        proxy_port = _free_port()

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path.startswith("/api/info"):
                    payload = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path.startswith("/manifest.webmanifest"):
                    payload = b'{"name":"OpenCode","short_name":"OpenCode","icons":[{"src":"icons/icon-192.png"}]}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/manifest+json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                payload = (
                    b"<!doctype html><html><title>OpenCode</title>"
                    b"<link rel=\"icon\" href=\"icons/favicon-32.png\">"
                    b"<script id=\"page\" type=\"application/json\">{\"build\":\"abc\"}</script>"
                    b"</html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("ETag", '"old"')
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_HEAD(self):
                self.do_GET()

        server = ThreadingHTTPServer(("127.0.0.1", upstream_port), Upstream)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        proc = subprocess.Popen(
            [
                sys.executable,
                str(self.root / "deploy" / "opencode" / "brand-proxy.py"),
                "--listen-host",
                "127.0.0.1",
                "--listen-port",
                str(proxy_port),
                "--upstream-host",
                "127.0.0.1",
                "--upstream-port",
                str(upstream_port),
                "--branding-dir",
                str(branding),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.time() + 5
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/", timeout=0.3) as response:
                        html = response.read().decode("utf-8")
                    break
                except OSError:
                    if proc.poll() is not None:
                        self.fail(proc.stderr.read().decode("utf-8", "replace"))
                    time.sleep(0.05)
            else:
                self.fail("brand proxy did not start")

            self.assertIn("<title>IMC Montan AI</title>", html)
            self.assertIn("/imc-brand/overlay.js", html)
            self.assertIn('{"build":"abc"}', html)

            head = urllib.request.Request(f"http://127.0.0.1:{proxy_port}/", method="HEAD")
            with urllib.request.urlopen(head, timeout=2) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"")
                self.assertGreater(int(response.headers["Content-Length"]), 0)

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/icons/favicon-32.png", timeout=2) as response:
                self.assertEqual(response.read(), favicon)
                self.assertEqual(response.headers.get_content_type(), "image/png")

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/imc-brand/overlay.js", timeout=2) as response:
                overlay = response.read().decode("utf-8")
            self.assertIn("IMC Montan AI", overlay)

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/api/info", timeout=2) as response:
                self.assertEqual(response.read(), b'{"ok":true}')

            with urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/manifest.webmanifest", timeout=2) as response:
                manifest = response.read().decode("utf-8")
            self.assertIn("IMC Montan AI", manifest)
            self.assertIn("/imc-brand/icon-192.png", manifest)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            server.shutdown()
            server.server_close()


@override_settings(
    **{**CONSOLE_SETTINGS, "LITELLM_BASE_URL": "http://127.0.0.1:4010"},
    DEBUG=True,
    AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK=True,
)
class LocalConsoleLiteLLMRefreshTests(TestCase):
    def test_refresh_reissues_keys_rejected_by_the_current_gateway(self):
        user = _staff("console-refresh@example.com")
        console = _console(user, 4, "password-refresh", key="sk-old-gateway")
        fake = _FakeLiteLLM()
        with tempfile.TemporaryDirectory() as raw:
            runtime = Path(raw) / f"u-{user.pk}" / "runtime.env"
            runtime.parent.mkdir()
            runtime.write_text("LITELLM_VIRTUAL_KEY=sk-old-gateway\n", encoding="utf-8")
            with (
                override_settings(OFFICE_AI_USERS_ROOT=raw),
                patch("core.ai_console.service.LiteLLMClient", return_value=fake),
                patch("core.ai_console.service.local_console_key_accepted", return_value=False),
                patch("core.ai_console.service.stop_container") as stop_container,
            ):
                refreshed = refresh_local_console_gateway_keys()
            self.assertEqual(refreshed, 1)
            console.refresh_from_db()
            self.assertEqual(
                decrypt_secret(console.litellm_virtual_key_encrypted),
                "sk-virtual-new-%s" % user.pk,
            )
            self.assertEqual(
                runtime.read_text(encoding="utf-8"),
                "LITELLM_VIRTUAL_KEY=sk-virtual-new-%s\n" % user.pk,
            )
            stop_container.assert_called_once_with(user.pk)

    def test_refresh_command_refuses_a_remote_gateway(self):
        with override_settings(LITELLM_BASE_URL="https://llm.example.test"):
            with self.assertRaises(CommandError):
                call_command("refresh_local_console_litellm")


class FakeMcpHttp:
    def __init__(self, status="failed"):
        self.status = status
        self.calls = []

    def request(self, method, url, json=None, auth=None, timeout=None):
        self.calls.append((method, url, json, auth))
        if method == "GET" and url.endswith("/api/mcp"):
            body = {
                "data": [
                    {
                        "name": "nextcloud",
                        "status": {"status": self.status},
                    }
                ]
            }
            return SimpleNamespace(status_code=200, content=b"{}", json=lambda: body)
        if method == "POST" and url.endswith("/connect"):
            self.status = "connected"
            return SimpleNamespace(status_code=204, content=b"", json=lambda: {})
        if method == "PUT" and "/api/experimental/mcp/" in url:
            self.status = "failed"
            return SimpleNamespace(status_code=204, content=b"", json=lambda: {})
        return SimpleNamespace(status_code=404, content=b"{}", json=lambda: {})


@override_settings(**{**CONSOLE_SETTINGS, "AI_CONSOLE_MCP_RESTORE": True})
class PersonalAiConsoleMcpRestoreTests(TestCase):
    def test_restore_connects_when_nextcloud_mcp_is_missing(self):
        from core.ai_console.mcp import restore_console_mcp
        from core.opencode_client import OpenCodeClient

        user = _staff("console-mcp@example.com")
        console = _console(user, 11, "password-mcp")
        http = FakeMcpHttp(status="failed")
        client = OpenCodeClient("http://127.0.0.1:4111", "password-mcp", http=http)
        with patch("core.ai_console.mcp._client_for", return_value=client):
            status = restore_console_mcp(console, force=True)
        self.assertEqual(status, "connected")
        self.assertTrue(any(call[0] == "POST" and call[1].endswith("/connect") for call in http.calls))
        self.assertTrue(all("password-mcp" not in call[1] for call in http.calls))
        self.assertTrue(all(call[2] is None or "password-mcp" not in str(call[2]) for call in http.calls))

    def test_restore_adds_server_when_it_is_absent(self):
        from core.ai_console.mcp import restore_console_mcp
        from core.opencode_client import OpenCodeClient

        user = _staff("console-mcp-missing@example.com")
        console = _console(user, 12, "password-mcp-missing")
        http = FakeMcpHttp(status="")
        http.status = ""

        def _request(method, url, json=None, auth=None, timeout=None):
            http.calls.append((method, url, json, auth))
            if method == "GET" and url.endswith("/api/mcp"):
                rows = []
                if http.status:
                    rows = [{"name": "nextcloud", "status": {"status": http.status}}]
                body = {"data": rows}
                return SimpleNamespace(status_code=200, content=b"{}", json=lambda: body)
            if method == "PUT":
                http.status = "failed"
                return SimpleNamespace(status_code=204, content=b"", json=lambda: {})
            if method == "POST" and url.endswith("/connect"):
                http.status = "connected"
                return SimpleNamespace(status_code=204, content=b"", json=lambda: {})
            return SimpleNamespace(status_code=404, content=b"{}", json=lambda: {})

        http.request = _request
        client = OpenCodeClient("http://127.0.0.1:4112", "password-mcp-missing", http=http)
        with patch("core.ai_console.mcp._client_for", return_value=client):
            status = restore_console_mcp(console, force=True)
        self.assertEqual(status, "connected")
        self.assertTrue(any(call[0] == "PUT" for call in http.calls))

    def test_restore_leaves_manual_reconnect_when_login_is_required(self):
        from core.ai_console.mcp import restore_console_mcp
        from core.opencode_client import OpenCodeClient

        user = _staff("console-mcp-auth@example.com")
        console = _console(user, 13, "password-mcp-auth")
        http = FakeMcpHttp(status="needs_auth")

        def _request(method, url, json=None, auth=None, timeout=None):
            http.calls.append((method, url, json, auth))
            if method == "GET" and url.endswith("/api/mcp"):
                body = {"data": [{"name": "nextcloud", "status": {"status": "needs_auth"}}]}
                return SimpleNamespace(status_code=200, content=b"{}", json=lambda: body)
            if method == "POST" and url.endswith("/connect"):
                return SimpleNamespace(status_code=204, content=b"", json=lambda: {})
            return SimpleNamespace(status_code=404, content=b"{}", json=lambda: {})

        http.request = _request
        client = OpenCodeClient("http://127.0.0.1:4113", "password-mcp-auth", http=http)
        with patch("core.ai_console.mcp._client_for", return_value=client):
            status = restore_console_mcp(console, force=True)
        self.assertEqual(status, "needs_auth")

    @patch("core.ai_console.views.issue_handoff_nonce", return_value="nonce")
    @patch("core.ai_console.views.restore_console_mcp")
    @patch("core.ai_console.views.apply_console_internet")
    @patch("core.ai_console.views.container_is_ready", return_value=True)
    def test_running_console_restores_mcp_without_wake(
        self, _ready, apply_internet, restore_mcp, _nonce
    ):
        user = _staff("console-mcp-running@example.com")
        console = _console(user, 14, "password-mcp-running")
        console.mounted_projects_digest = projects_digest(allowed_project_descriptors(user))
        console.save(update_fields=["mounted_projects_digest"])
        client = Client()
        client.force_login(user)
        response = client.get("/ai-console/")
        self.assertEqual(response.status_code, 302)
        restore_mcp.assert_called()
        apply_internet.assert_called()


@override_settings(**CONSOLE_SETTINGS)
class PersonalAiConsoleInternetAdminTests(TestCase):
    def setUp(self):
        self.admin_user = _superuser("console-inet-admin@example.com")
        self.staff = _staff("console-inet@example.com")
        self.console = _console(self.staff, 15, "password-inet")
        self.client = Client()
        self.client.force_login(self.admin_user)
        self.fake = _FakeLiteLLM()

    def test_new_console_keeps_internet_closed(self):
        self.assertFalse(self.console.internet_enabled)
        self.assertFalse(PersonalAiConsole._meta.get_field("internet_enabled").default)

    def test_admin_can_open_internet_for_one_user(self):
        with (
            patch("core.ai_console.service.LiteLLMClient", return_value=self.fake),
            patch(
                "core.ai_console.service.container_status",
                return_value={"state": "stopped", "mem_mb": 0, "uptime_sec": 0},
            ),
            patch("core.ai_console.service.container_is_ready", return_value=False),
            patch("core.ai_console.service.set_container_internet") as set_internet,
            patch("core.ai_console.service.stop_container"),
        ):
            response = self.client.post(
                f"/admin/core/personalaiconsole/{self.console.pk}/change/",
                {
                    "enabled": "on",
                    "internet_enabled": "on",
                    "monthly_budget_usd": "25.00",
                    "_save": "Save",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.console.refresh_from_db()
        self.assertTrue(self.console.internet_enabled)
        set_internet.assert_called_with(self.staff.pk, True)

    def test_other_console_stays_closed_when_one_user_is_opened(self):
        other = _staff("console-inet-other@example.com")
        other_console = _console(other, 16, "password-inet-other")
        with (
            patch("core.ai_console.service.LiteLLMClient", return_value=self.fake),
            patch(
                "core.ai_console.service.container_status",
                return_value={"state": "stopped", "mem_mb": 0, "uptime_sec": 0},
            ),
            patch("core.ai_console.service.container_is_ready", return_value=False),
            patch("core.ai_console.service.set_container_internet"),
            patch("core.ai_console.service.stop_container"),
        ):
            self.client.post(
                f"/admin/core/personalaiconsole/{self.console.pk}/change/",
                {
                    "enabled": "on",
                    "internet_enabled": "on",
                    "monthly_budget_usd": "25.00",
                    "_save": "Save",
                },
            )
        other_console.refresh_from_db()
        self.assertFalse(other_console.internet_enabled)


class PersonalAiConsoleInternetFilesTests(SimpleTestCase):
    root = Path(__file__).resolve().parents[1]

    def test_user_config_allows_web_tools_only_when_internet_is_on(self):
        helper = self.root / "deploy" / "opencode" / "write-user-files.py"
        template = self.root / "deploy" / "opencode" / "opencode.json.template"
        with tempfile.TemporaryDirectory() as raw:
            dest = Path(raw) / "users" / "u-7"
            closed = subprocess.run(
                [sys.executable, str(helper), "write", str(dest), "3", str(template)],
                input=json.dumps(
                    {
                        "opencode_password": "container-secret",
                        "litellm_virtual_key": "sk-virtual-test",
                        "projects": [],
                    }
                ),
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(closed.returncode, 0, closed.stderr)
            closed_cfg = json.loads((dest / "config" / "opencode.json").read_text(encoding="utf-8"))
            closed_rules = {(item["action"], item["effect"]) for item in closed_cfg["permissions"]}
            self.assertIn(("webfetch", "deny"), closed_rules)
            self.assertIn(("websearch", "deny"), closed_rules)
            self.assertIn("OPENCODE_INTERNET=0", (dest / "runtime.env").read_text(encoding="utf-8"))

            opened = subprocess.run(
                [sys.executable, str(helper), "write", str(dest), "3", str(template)],
                input=json.dumps(
                    {
                        "opencode_password": "container-secret",
                        "litellm_virtual_key": "sk-virtual-test",
                        "projects": [],
                        "internet_enabled": True,
                    }
                ),
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(opened.returncode, 0, opened.stderr)
            opened_cfg = json.loads((dest / "config" / "opencode.json").read_text(encoding="utf-8"))
            opened_rules = {(item["action"], item["effect"]) for item in opened_cfg["permissions"]}
            self.assertIn(("webfetch", "allow"), opened_rules)
            self.assertIn(("websearch", "allow"), opened_rules)
            self.assertIn(("shell", "deny"), opened_rules)
            self.assertIn("OPENCODE_INTERNET=1", (dest / "runtime.env").read_text(encoding="utf-8"))
            self.assertNotIn("container-secret", opened.stdout)
            self.assertNotIn("sk-virtual-test", opened.stdout)

    def test_set_internet_dry_run_rejects_bad_flag(self):
        ctl = self.root / "deploy" / "opencode" / "opencode-ctl.sh"
        env = {
            **dict(**{k: v for k, v in __import__("os").environ.items()}),
            "OPENCODE_CTL_DRY_RUN": "1",
            "OPENCODE_ROOT": str(self.root / "deploy" / "opencode"),
        }
        ok = subprocess.run(
            ["bash", str(ctl), "set-internet", "7", "on"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("SET_INTERNET=7:on", ok.stdout)
        bad = subprocess.run(
            ["bash", str(ctl), "set-internet", "7", "maybe"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertNotEqual(bad.returncode, 0)

    def test_deploy_restores_mcp_on_running_consoles(self):
        workflow = (self.root / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
        self.assertIn("restore_console_mcp", workflow)
        self.assertNotIn("systemctl reload nginx", workflow)
        dsh = (self.root / "deploy" / "dsh" / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertNotIn("internet_enabled", dsh)
        self.assertNotIn("OPENCODE_INTERNET", dsh)
