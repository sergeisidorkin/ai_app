"""HTTP endpoints for the OnlyOffice project panel. JSON routes use a bearer token."""

import json
from html import escape

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from projects_app.office_dsh import (
    OfficeDshError,
    cancel_turn,
    issue_user_token,
    read_document_token,
    read_user_token,
    refresh_turn,
    resolve_document,
    start_turn,
    turn_for_token,
)
from projects_app.office_ai import office_dsh_enabled
from projects_app.views import staff_required


def _dsh_disabled_json():
    return JsonResponse({"ok": False, "error": "Мост OnlyOffice к DSH выключен."}, status=404)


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
        raise OfficeDshError("Тело запроса не JSON.", 400) from exc
    if not isinstance(payload, dict):
        raise OfficeDshError("Тело запроса не JSON.", 400)
    return payload


def _json_error(exc: OfficeDshError):
    return JsonResponse({"ok": False, "error": exc.message}, status=exc.status)


def _turn_payload(turn):
    return {
        "ok": True,
        "turn_id": str(turn.pk),
        "status": turn.status,
        "answer": turn.answer,
        "error": turn.error,
    }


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


@login_required
@require_GET
def office_dsh_bootstrap(request):
    if not office_dsh_enabled():
        return _plugin_denial(request, "Мост OnlyOffice к DSH выключен.")
    if not staff_required(request.user):
        return _plugin_denial(request, "Плагин доступен только сотрудникам.")
    origin = (request.GET.get("origin") or "").strip()
    allowed = set(getattr(settings, "OFFICE_DSH_PLUGIN_ORIGINS", []) or [])
    if origin not in allowed:
        return _plugin_denial(request, "Источник плагина не разрешён.")
    token = issue_user_token(request.user)
    if request.GET.get("format") == "json":
        # Окно входа не должно уходить со страницы: переход после POST обрывает window.opener.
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
def office_dsh_resolve(request):
    if not office_dsh_enabled():
        return _dsh_disabled_json()
    try:
        user = read_user_token(_bearer(request))
        payload = _body(request)
        urls = payload.get("document_urls") or []
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list):
            raise OfficeDshError("Адрес документа не передан.", 400)
        resolved = resolve_document(user, urls)
    except OfficeDshError as exc:
        return _json_error(exc)
    resolved["ok"] = True
    return JsonResponse(resolved)


@csrf_exempt
@require_POST
def office_dsh_start(request):
    if not office_dsh_enabled():
        return _dsh_disabled_json()
    try:
        user, workspace, file_key = read_document_token(_bearer(request))
        payload = _body(request)
        turn = start_turn(
            user,
            workspace,
            file_key,
            str(payload.get("prompt") or ""),
            str(payload.get("selection") or ""),
            str(payload.get("preset") or ""),
        )
    except OfficeDshError as exc:
        return _json_error(exc)
    return JsonResponse(_turn_payload(turn))


@csrf_exempt
@require_GET
def office_dsh_turn(request, turn_id):
    if not office_dsh_enabled():
        return _dsh_disabled_json()
    try:
        token = _bearer(request)
        turn = turn_for_token(token, turn_id)
        user, workspace, file_key = read_document_token(token)
        from nextcloud_app.mcp_guard import refresh_onlyoffice_open

        refresh_onlyoffice_open(user, workspace, file_key)
        turn = refresh_turn(turn)
    except OfficeDshError as exc:
        return _json_error(exc)
    return JsonResponse(_turn_payload(turn))


@csrf_exempt
@require_POST
def office_dsh_cancel(request, turn_id):
    if not office_dsh_enabled():
        return _dsh_disabled_json()
    try:
        turn = turn_for_token(_bearer(request), turn_id)
        turn = cancel_turn(turn)
    except OfficeDshError as exc:
        return _json_error(exc)
    return JsonResponse(_turn_payload(turn))
