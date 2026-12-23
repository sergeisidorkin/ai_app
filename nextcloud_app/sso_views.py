"""Local-only Cloud open views that bind Nextcloud SSO to the current Django user."""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.views.decorators.http import require_GET

from .sso import (
    dumps_handoff_ticket,
    loads_handoff_ticket,
    local_nextcloud_sso_handoff_enabled,
    nextcloud_bounce_url,
    oidc_browser_base,
)

User = get_user_model()


def _staff_user(user):
    return bool(getattr(user, "is_authenticated", False) and getattr(user, "is_staff", False) and getattr(user, "is_active", False))


@login_required
@require_GET
def local_nextcloud_open(request):
    if not local_nextcloud_sso_handoff_enabled():
        return HttpResponseForbidden("Локальный вход в Облако выключен.")
    if not _staff_user(request.user):
        return HttpResponseForbidden("Облако доступно только сотрудникам.")
    ticket = dumps_handoff_ticket(request.user.pk)
    query = urlencode({"ticket": ticket})
    return HttpResponseRedirect(f"{oidc_browser_base()}/cloud/open/continue/?{query}")


@require_GET
def local_nextcloud_continue(request):
    if not local_nextcloud_sso_handoff_enabled():
        return HttpResponseForbidden("Локальный вход в Облако выключен.")
    ticket = str(request.GET.get("ticket") or "")
    try:
        payload = loads_handoff_ticket(ticket)
    except Exception:
        return HttpResponse("Ссылка входа в Облако устарела. Нажмите «Облако» ещё раз.", status=403)
    user = User.objects.filter(pk=payload.get("uid"), is_active=True, is_staff=True).first()
    if user is None:
        return HttpResponseForbidden("Облако доступно только сотрудникам.")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return HttpResponseRedirect(nextcloud_bounce_url())
