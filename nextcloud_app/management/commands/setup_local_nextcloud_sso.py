"""Prepare local Django OIDC credentials for Nextcloud SSO.

The command refuses to run unless DEBUG is on and Nextcloud is on loopback,
so a production process cannot rotate the live OIDC client by accident.
Secrets are written to gitignored files and never printed.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from oauth2_provider.generators import generate_client_secret
from oauth2_provider.models import get_application_model
from oauth2_provider.settings import oauth2_settings

from nextcloud_app.provisioning import sync_nextcloud_account_for_user


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
Application = get_application_model()
User = get_user_model()


class Command(BaseCommand):
    help = "Create the local Django OIDC client used by Nextcloud SSO."

    def add_arguments(self, parser):
        parser.add_argument(
            "--sync-users",
            action="store_true",
            help="Provision active staff users into local Nextcloud after the client exists.",
        )

    def handle(self, *args, **options):
        _assert_local_stand()
        key_path = _local_oidc_key_path()
        secret_path = _local_oidc_client_path()
        _ensure_rsa_key(key_path)
        _reload_oidc_key(key_path)

        client_id = (getattr(settings, "NEXTCLOUD_OIDC_CLIENT_ID", "") or "").strip() or "nextcloud-local"
        browser_base = _local_django_browser_base()
        nextcloud_base = (getattr(settings, "NEXTCLOUD_BASE_URL", "") or "").strip().rstrip("/")
        redirect_uris = " ".join(
            [
                f"{nextcloud_base}/apps/user_oidc/code",
                f"{nextcloud_base}/index.php/apps/user_oidc/code",
            ]
        )
        secret = _upsert_application(client_id, redirect_uris, secret_path)
        secret_path.write_text(
            "\n".join(
                [
                    f"NEXTCLOUD_OIDC_CLIENT_ID={client_id}",
                    f"NEXTCLOUD_OIDC_CLIENT_SECRET={secret}",
                    f"NEXTCLOUD_OIDC_DISCOVERY_URL=http://host.docker.internal:{urlparse(browser_base).port or 8000}/o/.well-known/openid-configuration",
                    f"NEXTCLOUD_OIDC_REDIRECT_URI={nextcloud_base}/apps/user_oidc/code",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        secret_path.chmod(0o600)

        synced = 0
        if options["sync_users"]:
            for user in User.objects.filter(is_staff=True, is_active=True).order_by("pk"):
                try:
                    sync_nextcloud_account_for_user(user.pk)
                    synced += 1
                except Exception as exc:
                    self.stderr.write(f"Skip {user.get_username()}: {exc}")

        payload = {
            "client_id": client_id,
            "issuer": f"{browser_base}/o",
            "discovery_url": (
                f"http://host.docker.internal:{urlparse(browser_base).port or 8000}"
                "/o/.well-known/openid-configuration"
            ),
            "redirect_uri": f"{nextcloud_base}/apps/user_oidc/code",
            "key_file": str(key_path),
            "secret_file": str(secret_path),
            "synced_users": synced,
        }
        self.stdout.write(json.dumps(payload, ensure_ascii=False))


def _assert_local_stand() -> None:
    if not getattr(settings, "DEBUG", False):
        raise CommandError("Local Nextcloud SSO setup is allowed only when DEBUG is true.")
    raw = (
        (getattr(settings, "NEXTCLOUD_BASE_URL", "") or "").strip()
        or (getattr(settings, "NEXTCLOUD_PROVISIONING_BASE_URL", "") or "").strip()
    )
    host = (urlparse(raw).hostname or "").strip().lower()
    if host not in LOOPBACK_HOSTS:
        raise CommandError("Local Nextcloud SSO setup requires a loopback NEXTCLOUD_BASE_URL.")


def _local_oidc_key_path() -> Path:
    return Path(settings.BASE_DIR) / "deploy" / "nextcloud" / "local-oidc.key"


def _local_oidc_client_path() -> Path:
    return Path(settings.BASE_DIR) / "deploy" / "nextcloud" / "local-oidc-client.env"


def _local_django_browser_base() -> str:
    issuer = (getattr(settings, "OIDC_ISSUER_URL", "") or "").strip().rstrip("/")
    if issuer.endswith("/o"):
        return issuer[: -len("/o")]
    return (getattr(settings, "BASE_URL", "") or "http://localhost:8000").rstrip("/")


def _ensure_rsa_key(path: Path) -> None:
    if path.is_file() and path.read_text(encoding="utf-8").strip():
        return
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path.write_bytes(pem)
    path.chmod(0o600)


def _reload_oidc_key(path: Path) -> None:
    pem = path.read_text(encoding="utf-8").strip()
    settings.OIDC_RSA_PRIVATE_KEY = pem
    provider = dict(getattr(settings, "OAUTH2_PROVIDER", {}) or {})
    provider["OIDC_ENABLED"] = True
    provider["OIDC_RSA_PRIVATE_KEY"] = pem
    settings.OAUTH2_PROVIDER = provider
    oauth2_settings.reload()


def _upsert_application(client_id: str, redirect_uris: str, secret_path: Path) -> str:
    secret = _existing_client_secret(secret_path)
    application = Application.objects.filter(client_id=client_id).first()
    if application is None:
        application = Application(client_id=client_id, name="nextcloud-local")
        secret = secret or generate_client_secret()
    elif not secret:
        secret = generate_client_secret()
    application.name = "nextcloud-local"
    application.client_type = Application.CLIENT_CONFIDENTIAL
    application.authorization_grant_type = Application.GRANT_AUTHORIZATION_CODE
    application.algorithm = Application.RS256_ALGORITHM
    application.redirect_uris = redirect_uris
    application.skip_authorization = True
    if secret:
        application.client_secret = secret
        application.hash_client_secret = True
    application.save()
    return secret


def _existing_client_secret(secret_path: Path) -> str:
    if not secret_path.is_file():
        return ""
    for line in secret_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("NEXTCLOUD_OIDC_CLIENT_SECRET="):
            return line.split("=", 1)[1].strip()
    return ""
