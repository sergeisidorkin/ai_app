"""HTTP endpoints for the personal AI console."""

from __future__ import annotations

import base64
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import (
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from core.ai_console.access import user_can_open_ai_console
from core.ai_console.crypto import decrypt_secret
from core.ai_console.ctl import OpenCodeCtlError, container_is_ready, list_drafts, read_draft
from core.ai_console.mcp import restore_console_mcp
from core.ai_console.service import (
    AiConsoleError,
    apply_console_internet,
    console_mounts_are_current,
    consume_handoff_nonce,
    ensure_console_running,
    get_or_create_console,
    issue_handoff_nonce,
    touch_console,
)
from core.ai_console.tickets import (
    cookie_name,
    dumps_console_cookie,
    dumps_handoff_ticket,
    loads_console_cookie,
    loads_handoff_ticket,
    session_expiry_timestamp,
)
from core.cloud_storage import CloudStorageNotReadyError, upload_file
from core.models import PersonalAiConsole

User = get_user_model()


def _public_console_url() -> str:
    return str(getattr(settings, "AI_CONSOLE_PUBLIC_URL", "") or "https://ai.imcmontanai.ru").rstrip("/")


def _internal_header_ok(request) -> bool:
    expected = str(getattr(settings, "AI_CONSOLE_INTERNAL_HEADER_VALUE", "1") or "1")
    header = str(getattr(settings, "AI_CONSOLE_INTERNAL_HEADER", "X-Ai-Console-Internal") or "")
    meta_key = "HTTP_" + header.upper().replace("-", "_")
    return str(request.META.get(meta_key) or "") == expected


def _deny_console():
    return HttpResponseForbidden("Персональная консоль ИИ недоступна.")


def safe_next_path(raw) -> str:
    value = str(raw or "/").strip() or "/"
    if not value.startswith("/") or value.startswith("//") or "\\" in value or "://" in value:
        return "/"
    return value


@login_required
def ai_console_entry(request):
    if not user_can_open_ai_console(request.user):
        return _deny_console()
    next_path = safe_next_path(request.GET.get("next"))
    try:
        console = get_or_create_console(request.user)
        running = container_is_ready(request.user.pk)
    except AiConsoleError as exc:
        return render(
            request,
            "core/ai_console_wake.html",
            {"error": str(exc), "next_path": next_path, "drafts": []},
            status=exc.status,
        )
    except OpenCodeCtlError:
        running = False
        console = PersonalAiConsole.objects.filter(user=request.user).first()
    drafts = []
    try:
        drafts = list_drafts(request.user.pk)
    except OpenCodeCtlError:
        drafts = []
    if running and console is not None and console_mounts_are_current(request.user, console):
        apply_console_internet(console)
        restore_console_mcp(console, force=True)
        return _redirect_with_ticket(request, console, next_path)
    return render(
        request,
        "core/ai_console_wake.html",
        {
            "error": "",
            "next_path": next_path,
            "drafts": drafts,
            "wake_url": "/ai-console/wake/",
        },
    )


def _redirect_with_ticket(request, console, next_path):
    nonce = issue_handoff_nonce(console)
    ticket = dumps_handoff_ticket(
        user_id=request.user.pk,
        nonce=nonce,
        session_expires_at=session_expiry_timestamp(request),
    )
    query = urlencode({"ticket": ticket, "next": next_path})
    return HttpResponseRedirect(f"{_public_console_url()}/_auth/handoff?{query}")


@login_required
@require_POST
def ai_console_wake(request):
    if not user_can_open_ai_console(request.user):
        return JsonResponse({"ok": False, "error": "Персональная консоль ИИ недоступна."}, status=403)
    next_path = safe_next_path(request.POST.get("next") or request.GET.get("next"))
    try:
        console = ensure_console_running(request.user)
    except AiConsoleError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=exc.status)
    nonce = issue_handoff_nonce(console)
    ticket = dumps_handoff_ticket(
        user_id=request.user.pk,
        nonce=nonce,
        session_expires_at=session_expiry_timestamp(request),
    )
    query = urlencode({"ticket": ticket, "next": next_path})
    return JsonResponse(
        {
            "ok": True,
            "redirect": f"{_public_console_url()}/_auth/handoff?{query}",
        }
    )


@csrf_exempt
@require_GET
def ai_console_handoff(request):
    ticket = str(request.GET.get("ticket") or "")
    next_path = safe_next_path(request.GET.get("next"))
    try:
        payload = loads_handoff_ticket(ticket)
    except Exception:
        return HttpResponse("Ссылка входа устарела. Откройте консоль ещё раз.", status=403)
    user = User.objects.filter(pk=payload.get("uid"), is_active=True, is_staff=True).first()
    if user is None or not user_can_open_ai_console(user):
        return HttpResponse("Персональная консоль ИИ недоступна.", status=403)
    console = PersonalAiConsole.objects.filter(user=user, enabled=True).first()
    if console is None or not consume_handoff_nonce(console, str(payload.get("nonce") or "")):
        return HttpResponse("Ссылка входа уже использована. Откройте консоль ещё раз.", status=403)
    response = HttpResponseRedirect(f"{_public_console_url()}{next_path}")
    cookie_domain = str(getattr(settings, "AI_CONSOLE_COOKIE_DOMAIN", "") or "").strip() or None
    try:
        max_age = max(int(payload.get("exp") or 0) - int(__import__("time").time()), 60)
    except Exception:
        max_age = 60
    response.set_cookie(
        cookie_name(),
        dumps_console_cookie(user_id=user.pk, session_expires_at=int(payload.get("exp") or 0)),
        max_age=max_age,
        domain=cookie_domain,
        path="/",
        secure=bool(getattr(settings, "AI_CONSOLE_COOKIE_SECURE", not settings.DEBUG)),
        httponly=True,
        samesite="Lax",
    )
    return response


@csrf_exempt
def ai_console_auth_check(request):
    if not _internal_header_ok(request):
        return HttpResponse(status=401)
    raw = request.COOKIES.get(cookie_name()) or ""
    try:
        payload = loads_console_cookie(raw)
    except Exception:
        return HttpResponse(status=401)
    user = User.objects.filter(pk=payload.get("uid")).first()
    if user is None or not user.is_active or not user_can_open_ai_console(user):
        if user is not None and not user.is_active:
            from core.ai_console.service import revoke_console_access

            revoke_console_access(user)
        return HttpResponse(status=401)
    console = PersonalAiConsole.objects.filter(user=user, enabled=True).first()
    if console is None:
        return HttpResponse(status=401)
    try:
        running = container_is_ready(user.pk)
    except OpenCodeCtlError:
        running = False
    # nginx auth_request only forwards 2xx, 401, and 403. A stopped container,
    # a stale image, or a stale project mount set must use 403 so the wake
    # redirect can run.
    if not running or not console_mounts_are_current(user, console):
        return HttpResponse(status=403)
    try:
        password = decrypt_secret(console.opencode_password_encrypted)
    except Exception:
        return HttpResponse(status=403)
    if not password:
        return HttpResponse(status=403)
    touch_console(console)
    token = base64.b64encode(f"opencode:{password}".encode("utf-8")).decode("ascii")
    response = HttpResponse(status=200)
    response["X-Upstream-Port"] = str(console.host_port)
    response["X-Upstream-Auth"] = f"Basic {token}"
    return response


@login_required
@require_POST
def ai_console_upload_draft(request):
    if not user_can_open_ai_console(request.user):
        return _deny_console()
    name = str(request.POST.get("name") or "").strip()
    if not name or "/" in name or "\\" in name or name in {".", ".."}:
        return HttpResponse("Некорректное имя черновика.", status=400)
    try:
        data = read_draft(request.user.pk, name)
    except OpenCodeCtlError:
        return HttpResponse("Черновик не найден.", status=404)
    folder = str(getattr(settings, "AI_CONSOLE_DRAFTS_NEXTCLOUD_ROOT", "") or "99_AI_Черновики").strip("/")
    username = str(request.user.username or f"user-{request.user.pk}")
    remote = f"/{folder}/{username}/{name}"
    try:
        ok = upload_file(request.user, remote, data, overwrite=True)
    except CloudStorageNotReadyError as exc:
        return HttpResponse(str(exc), status=503)
    if not ok:
        return HttpResponse("Не удалось выгрузить черновик в Nextcloud.", status=502)
    return HttpResponseRedirect("/ai-console/?uploaded=1")
