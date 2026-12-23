"""Local Cloud SSO handoff between Django hosts and loopback Nextcloud.

Production keeps the direct Nextcloud OIDC login URL. The local stand can open
the app on localhost while OIDC authorize stays on 127.0.0.1, and those hosts
do not share the Django session cookie.
"""

from __future__ import annotations

from urllib.parse import urlparse, urlsplit, urlunsplit

from django.conf import settings
from django.core import signing

HANDOFF_SALT = "local-nextcloud-sso-handoff"
HANDOFF_MAX_AGE = 60
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
LOCAL_BOUNCE_PATH = "/apps/local_cloud_sso/open"


def local_nextcloud_sso_handoff_enabled() -> bool:
    if not getattr(settings, "DEBUG", False):
        return False
    if not getattr(settings, "LOCAL_NEXTCLOUD_SSO_HANDOFF", False):
        return False
    if not getattr(settings, "NEXTCLOUD_SSO_ENABLED", False):
        return False
    raw = (getattr(settings, "NEXTCLOUD_BASE_URL", "") or "").strip()
    host = (urlparse(raw).hostname or "").strip().lower()
    return host in LOOPBACK_HOSTS


def oidc_browser_base() -> str:
    issuer = (getattr(settings, "OIDC_ISSUER_URL", "") or "").strip().rstrip("/")
    if issuer.endswith("/o"):
        return issuer[: -len("/o")]
    return "http://127.0.0.1:8000"


def dumps_handoff_ticket(user_id: int) -> str:
    return signing.dumps({"uid": int(user_id)}, salt=HANDOFF_SALT)


def loads_handoff_ticket(ticket: str) -> dict:
    return signing.loads(ticket, salt=HANDOFF_SALT, max_age=HANDOFF_MAX_AGE)


def nextcloud_bounce_url() -> str:
    base = (getattr(settings, "NEXTCLOUD_BASE_URL", "") or "").strip()
    split = urlsplit(base)
    return urlunsplit((split.scheme, split.netloc, LOCAL_BOUNCE_PATH, "", ""))
