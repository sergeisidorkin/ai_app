import json
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.management import call_command
from django.core.management.base import CommandError
from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from oauth2_provider.settings import oauth2_settings

from nextcloud_app.services import build_nextcloud_overview
from nextcloud_app.sso import dumps_handoff_ticket


ROOT = Path(__file__).resolve().parents[1]


def _rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


class LocalNextcloudStandFilesTests(SimpleTestCase):
    def test_production_oidc_discovery_and_compose_stay_unchanged(self):
        base = (ROOT / "settings" / "base.py").read_text(encoding="utf-8")
        prod = (ROOT / "settings" / "prod.py").read_text(encoding="utf-8")
        local = (ROOT / "settings" / "local.py").read_text(encoding="utf-8")
        prod_compose = (ROOT / "deploy" / "nextcloud" / "docker-compose.yml").read_text(encoding="utf-8")
        local_compose = (ROOT / "deploy" / "nextcloud" / "docker-compose.local.yml").read_text(encoding="utf-8")
        oidc_urls = (ROOT / "core" / "oidc_urls.py").read_text(encoding="utf-8")

        self.assertIn('LOCAL_OIDC_DOCKER_DISCOVERY = env.bool("LOCAL_OIDC_DOCKER_DISCOVERY", default=False)', base)
        self.assertNotIn("LOCAL_OIDC_DOCKER_DISCOVERY = True", prod)
        self.assertIn("LOCAL_OIDC_DOCKER_DISCOVERY = True", local)
        self.assertIn("http://127.0.0.1:8091", local)
        self.assertNotIn("http://127.0.0.1:8091", prod)
        self.assertNotIn("host.docker.internal:host-gateway", prod_compose)
        self.assertIn("host.docker.internal:host-gateway", local_compose)
        self.assertIn("LocalConnectDiscoveryInfoView", oidc_urls)
        self.assertIn("oauth2_views.ConnectDiscoveryInfoView", oidc_urls)
        self.assertIn('LOCAL_NEXTCLOUD_SSO_HANDOFF = env.bool("LOCAL_NEXTCLOUD_SSO_HANDOFF", default=False)', base)
        self.assertNotIn("LOCAL_NEXTCLOUD_SSO_HANDOFF = True", prod)
        self.assertIn("LOCAL_NEXTCLOUD_SSO_HANDOFF = True", local)
        self.assertNotIn("local_cloud_sso", prod_compose)
        self.assertIn("local_cloud_sso", local_compose)

    def test_local_sso_script_does_not_touch_production_paths(self):
        script = (ROOT / "scripts" / "dev_nextcloud_sso_up.sh").read_text(encoding="utf-8")
        self.assertIn("setup_local_nextcloud_sso", script)
        self.assertIn("host.docker.internal", script)
        self.assertIn("--unique-uid=0", script)
        self.assertIn("--mapping-uid=nextcloud_uid", script)
        self.assertIn("allow_insecure_http", script)
        self.assertIn("app:enable local_cloud_sso", script)
        self.assertIn("config:app:set local_cloud_sso oidc_provider_id", script)
        self.assertNotIn("/opt/nextcloud/", script)
        controller = (
            ROOT / "deploy" / "nextcloud" / "local-cloud-sso" / "lib" / "Controller" / "OpenController.php"
        ).read_text(encoding="utf-8")
        self.assertIn("oidc_provider_id", controller)
        self.assertNotIn("'providerId' => 1", controller)
        self.assertIn("Production Nextcloud, compose, and env files stay unchanged.", script)


class LocalNextcloudSsoCommandTests(SimpleTestCase):
    @override_settings(DEBUG=False, NEXTCLOUD_BASE_URL="http://127.0.0.1:8091")
    def test_command_refuses_non_debug(self):
        with self.assertRaises(CommandError):
            call_command("setup_local_nextcloud_sso")

    @override_settings(DEBUG=True, NEXTCLOUD_BASE_URL="https://cloud.imcmontanai.ru")
    def test_command_refuses_remote_nextcloud(self):
        with self.assertRaises(CommandError):
            call_command("setup_local_nextcloud_sso")


class LocalOidcDiscoveryTests(TestCase):
    def setUp(self):
        self.pem = _rsa_pem()
        self.oauth = {
            "OAUTH2_VALIDATOR_CLASS": "core.oidc.IMCOAuth2Validator",
            "OIDC_ENABLED": True,
            "OIDC_RSA_PRIVATE_KEY": self.pem,
            "OIDC_ISS_ENDPOINT": "http://localhost:8000/o",
            "SCOPES": {
                "openid": "OpenID Connect scope",
                "profile": "Basic profile information",
                "email": "Email address",
            },
            "DEFAULT_SCOPES": ["openid", "profile", "email"],
            "REQUEST_APPROVAL_PROMPT": "auto",
            "OIDC_RESPONSE_TYPES_SUPPORTED": ["code"],
        }
        oauth2_settings.reload()

    def tearDown(self):
        oauth2_settings.reload()

    def test_browser_discovery_keeps_local_django_host(self):
        with override_settings(
            LOCAL_OIDC_DOCKER_DISCOVERY=True,
            OAUTH2_PROVIDER=self.oauth,
            ALLOWED_HOSTS=["localhost", "127.0.0.1", "host.docker.internal", "testserver"],
        ):
            oauth2_settings.reload()
            response = Client().get(
                reverse("oauth2_provider:oidc-connect-discovery-info"),
                HTTP_HOST="localhost:8000",
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["issuer"], "http://localhost:8000/o")
        self.assertEqual(urlsplit(payload["authorization_endpoint"]).hostname, "localhost")
        self.assertEqual(urlsplit(payload["token_endpoint"]).hostname, "localhost")

    def test_docker_discovery_rewrites_only_server_side_endpoints(self):
        with override_settings(
            LOCAL_OIDC_DOCKER_DISCOVERY=True,
            OAUTH2_PROVIDER=self.oauth,
            ALLOWED_HOSTS=["localhost", "127.0.0.1", "host.docker.internal", "testserver"],
        ):
            oauth2_settings.reload()
            response = Client().get(
                reverse("oauth2_provider:oidc-connect-discovery-info"),
                HTTP_HOST="host.docker.internal:8000",
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["issuer"], "http://localhost:8000/o")
        self.assertEqual(urlsplit(payload["authorization_endpoint"]).hostname, "localhost")
        self.assertEqual(urlsplit(payload["token_endpoint"]).hostname, "host.docker.internal")
        self.assertEqual(urlsplit(payload["jwks_uri"]).hostname, "host.docker.internal")
        self.assertEqual(urlsplit(payload["userinfo_endpoint"]).hostname, "host.docker.internal")

    def test_production_flag_does_not_rewrite_docker_discovery(self):
        with override_settings(
            LOCAL_OIDC_DOCKER_DISCOVERY=False,
            OAUTH2_PROVIDER=self.oauth,
            ALLOWED_HOSTS=["localhost", "127.0.0.1", "host.docker.internal", "testserver"],
        ):
            oauth2_settings.reload()
            response = Client().get(
                reverse("oauth2_provider:oidc-connect-discovery-info"),
                HTTP_HOST="host.docker.internal:8000",
            )
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content.decode("utf-8"))
        self.assertEqual(urlsplit(payload["token_endpoint"]).hostname, "localhost")


@override_settings(
    DEBUG=True,
    LOCAL_NEXTCLOUD_SSO_HANDOFF=True,
    NEXTCLOUD_SSO_ENABLED=True,
    NEXTCLOUD_BASE_URL="http://127.0.0.1:8091",
    NEXTCLOUD_OIDC_LOGIN_PATH="/apps/user_oidc/login/1",
    OIDC_ISSUER_URL="http://127.0.0.1:8000/o",
)
class LocalNextcloudSsoHandoffTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="dvornikov-local",
            email="dvornikov-local@example.com",
            password="Secret123!",
            is_staff=True,
            is_active=True,
        )
        self.other = user_model.objects.create_user(
            username="borodkin-local",
            email="borodkin-local@example.com",
            password="Secret123!",
            is_staff=True,
            is_active=True,
        )

    def test_local_cloud_launch_uses_django_handoff(self):
        overview = build_nextcloud_overview(self.user)
        self.assertEqual(overview["nextcloud_launch_url"], "/cloud/open/")

    def test_remote_nextcloud_keeps_direct_oidc_login(self):
        with override_settings(NEXTCLOUD_BASE_URL="https://cloud.imcmontanai.ru"):
            overview = build_nextcloud_overview(self.user)
        self.assertEqual(
            overview["nextcloud_launch_url"],
            "https://cloud.imcmontanai.ru/apps/user_oidc/login/1",
        )

    def test_open_sends_the_current_django_user_to_the_oidc_host(self):
        client = Client()
        client.force_login(self.user)
        response = client.get("/cloud/open/", HTTP_HOST="localhost:8000")
        self.assertEqual(response.status_code, 302)
        location = response["Location"]
        self.assertTrue(location.startswith("http://127.0.0.1:8000/cloud/open/continue/?ticket="))

    def test_continue_replaces_a_stale_oidc_host_session(self):
        client = Client()
        client.force_login(self.other)
        ticket = dumps_handoff_ticket(self.user.pk)
        response = client.get(
            f"/cloud/open/continue/?ticket={ticket}",
            HTTP_HOST="127.0.0.1:8000",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "http://127.0.0.1:8091/apps/local_cloud_sso/open")
        self.assertEqual(int(client.session["_auth_user_id"]), self.user.pk)
