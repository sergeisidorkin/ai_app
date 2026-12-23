"""HTTP endpoints for the OnlyOffice OpenCode panel."""

import json
from html import escape

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from nextcloud_app.mcp_guard import refresh_onlyoffice_open
from projects_app.office_ai import (
    OfficeAiError,
    cancel_turn,
    issue_user_token,
    office_ai_enabled,
    read_document_token,
    read_user_token,
    resolve_office_document,
    office_console_open_url,
    prepare_office_console,
    office_model_catalog,
    office_select_model,
    refresh_turn,
    start_turn,
    stream_turn,
    turn_for_token,
)
from projects_app.office_dsh import OfficeDshError
from projects_app.views import staff_required


def _bearer(request):
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def _body(request):
    if not request.body:
        return {}
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OfficeAiError("Тело запроса не JSON.", 400) from exc
    if not isinstance(payload, dict):
        raise OfficeAiError("Тело запроса не JSON.", 400)
    return payload


def _json_error(exc: OfficeAiError):
    return JsonResponse({"ok": False, "error": exc.message}, status=exc.status)


def _disabled():
    return JsonResponse({"ok": False, "error": "Мост OnlyOffice к OpenCode выключен."}, status=404)


def _plugin_page(body):
    return (
        "<!DOCTYPE html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
        "<title>Подключение панели</title></head><body>"
        f"{body}"
        "<p><button type=\"button\" onclick=\"window.close()\">Закрыть</button></p>"
        "</body></html>"
    )


def _plugin_denial(request, message):
    if request.GET.get("format") == "json":
        return JsonResponse({"ok": False, "error": message}, status=403)
    return HttpResponseForbidden(_plugin_page(f"<p>{escape(message)}</p>"))


def _read_user(token):
    try:
        return read_user_token(token)
    except OfficeDshError as exc:
        raise OfficeAiError(exc.message, exc.status) from exc


def _read_document(token):
    try:
        return read_document_token(token)
    except OfficeDshError as exc:
        raise OfficeAiError(exc.message, exc.status) from exc


def office_ai_bootstrap_origins():
    allowed = set(getattr(settings, "OFFICE_DSH_PLUGIN_ORIGINS", []) or [])
    for key in ("OFFICE_DSH_BRIDGE_ORIGIN", "AI_CONSOLE_APP_URL"):
        value = str(getattr(settings, key, "") or "").strip().rstrip("/")
        if value:
            allowed.add(value)
    allowed.update({"http://127.0.0.1:8000", "http://localhost:8000"})
    return allowed


@login_required
@require_GET
def office_ai_bootstrap(request):
    if not office_ai_enabled():
        return _plugin_denial(request, "Мост OnlyOffice к OpenCode выключен.")
    if not staff_required(request.user):
        return _plugin_denial(request, "Плагин доступен только сотрудникам.")
    origin = (request.GET.get("origin") or "").strip()
    if origin not in office_ai_bootstrap_origins():
        return _plugin_denial(request, "Источник плагина не разрешён.")
    token = issue_user_token(request.user)
    if request.GET.get("format") == "json":
        return JsonResponse(
            {"ok": True, "type": "office-dsh-user", "token": token, "origin": origin}
        )
    payload = json.dumps({"type": "office-dsh-user", "token": token})
    target = json.dumps(origin)
    html = _plugin_page(
        f"""<p>Панель OnlyOffice подключена. Это окно можно закрыть.</p>
<script>
var payload = {payload};
var target = {target};
if (window.opener) {{
  window.opener.postMessage(payload, target);
}}
window.setTimeout(function () {{ window.close(); }}, 400);
</script>"""
    )
    return HttpResponse(html)


@csrf_exempt
@require_POST
def office_ai_resolve(request):
    if not office_ai_enabled():
        return _disabled()
    try:
        user = _read_user(_bearer(request))
        payload = _body(request)
        urls = payload.get("document_urls") or []
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list):
            raise OfficeAiError("Адрес документа не передан.", 400)
        resolved = resolve_office_document(user, urls)
    except OfficeAiError as exc:
        return _json_error(exc)
    resolved["ok"] = True
    return JsonResponse(resolved)


@csrf_exempt
@require_POST
def office_ai_start(request):
    if not office_ai_enabled():
        return _disabled()
    try:
        user, workspace, file_key = _read_document(_bearer(request))
        payload = _body(request)
        turn = start_turn(
            user,
            workspace,
            file_key,
            str(payload.get("prompt") or ""),
            str(payload.get("selection") or ""),
            str(payload.get("preset") or ""),
            str(payload.get("document_text") or ""),
            headings=str(payload.get("headings") or ""),
            current_paragraph=str(payload.get("current_paragraph") or ""),
        )
    except OfficeAiError as exc:
        return _json_error(exc)
    return JsonResponse(
        {
            "ok": True,
            "turn_id": str(turn.pk),
            "status": turn.status,
            "live_chars": turn.live_chars,
            "session_id": turn.chat.opencode_session_id,
        }
    )


@csrf_exempt
@require_GET
def office_ai_stream(request, turn_id):
    if not office_ai_enabled():
        return _disabled()
    try:
        token = _bearer(request) or (request.GET.get("token") or "")
        turn = turn_for_token(token, turn_id)
        user, workspace, file_key = _read_document(token)
        refresh_onlyoffice_open(user, workspace, file_key)
    except OfficeAiError as exc:
        return _json_error(exc)
    response = StreamingHttpResponse(
        stream_turn(turn),
        content_type="text/event-stream; charset=utf-8",
    )
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response


@csrf_exempt
@require_POST
def office_ai_ready(request):
    if not office_ai_enabled():
        return _disabled()
    try:
        user, workspace, file_key = _read_document(_bearer(request))
        refresh_onlyoffice_open(user, workspace, file_key)
        prepared = prepare_office_console(user, workspace, file_key)
    except OfficeAiError as exc:
        return _json_error(exc)
    return JsonResponse({"ok": True, **prepared})


@csrf_exempt
@require_POST
def office_ai_heartbeat(request):
    if not office_ai_enabled():
        return _disabled()
    try:
        user, workspace, file_key = _read_document(_bearer(request))
        refresh_onlyoffice_open(user, workspace, file_key)
    except OfficeAiError as exc:
        return _json_error(exc)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_POST
def office_ai_models(request):
    if not office_ai_enabled():
        return _disabled()
    try:
        user, workspace, file_key = _read_document(_bearer(request))
        refresh_onlyoffice_open(user, workspace, file_key)
        catalog = office_model_catalog(user, workspace, file_key)
    except OfficeAiError as exc:
        return _json_error(exc)
    return JsonResponse({"ok": True, **catalog})


@csrf_exempt
@require_POST
def office_ai_model_select(request):
    if not office_ai_enabled():
        return _disabled()
    try:
        user, workspace, file_key = _read_document(_bearer(request))
        payload = _body(request)
        refresh_onlyoffice_open(user, workspace, file_key)
        selected = office_select_model(
            user,
            workspace,
            file_key,
            str(payload.get("id") or ""),
            str(payload.get("providerID") or ""),
            str(payload.get("variant") or ""),
        )
    except OfficeAiError as exc:
        return _json_error(exc)
    return JsonResponse({"ok": True, **selected})


@csrf_exempt
@require_GET
def office_ai_turn(request, turn_id):
    if not office_ai_enabled():
        return _disabled()
    try:
        token = _bearer(request) or (request.GET.get("token") or "")
        turn = turn_for_token(token, turn_id)
        user, workspace, file_key = _read_document(token)
        refresh_onlyoffice_open(user, workspace, file_key)
        turn = refresh_turn(turn)
    except OfficeAiError as exc:
        return _json_error(exc)
    return JsonResponse(
        {
            "ok": True,
            "turn_id": str(turn.pk),
            "status": turn.status,
            "answer": turn.answer,
            "error": turn.error,
        }
    )


@csrf_exempt
@require_POST
def office_ai_cancel(request, turn_id):
    if not office_ai_enabled():
        return _disabled()
    try:
        turn = turn_for_token(_bearer(request), turn_id)
        turn = cancel_turn(turn)
    except OfficeAiError as exc:
        return _json_error(exc)
    return JsonResponse({"ok": True, "turn_id": str(turn.pk), "status": turn.status, "error": turn.error})


@login_required
@require_GET
def office_ai_panel_ui(request):
    if not office_ai_enabled():
        return HttpResponse("Мост OnlyOffice к OpenCode выключен.", status=404)
    if not staff_required(request.user):
        return HttpResponseForbidden("Плагин доступен только сотрудникам.")
    origins = list(getattr(settings, "OFFICE_DSH_PLUGIN_ORIGINS", []) or [])
    response = render(
        request,
        "projects_app/office_ai_panel.html",
        {
            "console_url": office_console_open_url(),
            "plugin_origins": origins,
            "user_token": issue_user_token(request.user),
        },
    )
    # Nextcloud embeds the editor, so every ancestor must be listed. Keep the
    # cloud host out of OFFICE_DSH_PLUGIN_ORIGINS: that list also gates
    # postMessage and bootstrap, and the iframe parent is the office origin.
    frame_ancestors = ["'self'", *origins]
    cloud_origin = "https://cloud.imcmontanai.ru"
    if cloud_origin not in frame_ancestors:
        frame_ancestors.append(cloud_origin)
    ancestors = " ".join(frame_ancestors)
    response["Content-Security-Policy"] = f"frame-ancestors {ancestors}"
    response["Cache-Control"] = "no-store"
    return response
