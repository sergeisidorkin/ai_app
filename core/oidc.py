from __future__ import annotations

import json
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.http import HttpResponseForbidden, JsonResponse

from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.views import AuthorizationView
from oauth2_provider.views.oidc import ConnectDiscoveryInfoView


class IMCOAuth2Validator(OAuth2Validator):
    oidc_claim_scope = dict(OAuth2Validator.oidc_claim_scope)
    oidc_claim_scope.update(
        {
            "is_staff": "profile",
            "nextcloud_uid": "profile",
            "groups": "profile",
            "quota": "profile",
        }
    )

    def get_additional_claims(self):
        return {
            "name": lambda request: " ".join(
                part for part in [request.user.first_name, request.user.last_name] if part
            )
            or request.user.get_username(),
            "given_name": lambda request: (request.user.first_name or "").strip(),
            "family_name": lambda request: (request.user.last_name or "").strip(),
            "preferred_username": lambda request: request.user.get_username(),
            "email": lambda request: (request.user.email or "").strip(),
            "email_verified": lambda request: bool((request.user.email or "").strip()),
            "is_staff": lambda request: bool(request.user.is_staff),
            "nextcloud_uid": lambda request: f"ncstaff-{request.user.pk}",
            "groups": lambda request: list(request.user.groups.order_by("name").values_list("name", flat=True)),
            "quota": lambda request: "",
        }

    def get_claim_dict(self, request):
        claims = super().get_claim_dict(request)
        claims["sub"] = lambda r: f"django:{r.user.pk}"
        return claims


class StaffAwareAuthorizationView(AuthorizationView):
    def dispatch(self, request, *args, **kwargs):
        client_id = request.GET.get("client_id") or request.POST.get("client_id")
        staff_only_client_ids = set(getattr(settings, "OIDC_STAFF_ONLY_CLIENT_IDS", ()))

        if request.user.is_authenticated and client_id in staff_only_client_ids and not request.user.is_staff:
            return HttpResponseForbidden("This OIDC client is available only for staff users.")

        return super().dispatch(request, *args, **kwargs)


class LocalConnectDiscoveryInfoView(ConnectDiscoveryInfoView):
    """Keep browser OIDC login on the local Django host.

    Nextcloud in Docker fetches discovery through ``host.docker.internal``.
    Token, JWKS, and userinfo must stay reachable from that container, while
    the authorization endpoint must stay on the same host as the Django
    session cookie. Production does not enable this view.
    """

    docker_fetch_host = "host.docker.internal"
    server_side_keys = ("token_endpoint", "userinfo_endpoint", "jwks_uri")

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        if not getattr(settings, "LOCAL_OIDC_DOCKER_DISCOVERY", False):
            return response
        request_host = (request.get_host() or "").split(":")[0].strip().lower()
        if request_host != self.docker_fetch_host:
            return response
        if getattr(response, "status_code", 0) != 200:
            return response

        payload = json.loads(response.content.decode("utf-8"))
        docker_origin = _local_oidc_docker_origin(payload)
        for key in self.server_side_keys:
            value = payload.get(key)
            if value:
                payload[key] = _replace_url_origin(str(value), docker_origin)

        rewritten = JsonResponse(payload)
        rewritten["Access-Control-Allow-Origin"] = "*"
        return rewritten


def _local_oidc_docker_origin(payload: dict) -> str:
    for key in ("authorization_endpoint", "issuer", "token_endpoint"):
        raw = str(payload.get(key) or "").strip()
        if not raw:
            continue
        parsed = urlsplit(raw)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return f"http://host.docker.internal:{port}"
    return "http://host.docker.internal:8000"


def _replace_url_origin(url: str, origin: str) -> str:
    parsed = urlsplit(url)
    replacement = urlsplit(origin)
    return urlunsplit((replacement.scheme, replacement.netloc, parsed.path, parsed.query, parsed.fragment))
