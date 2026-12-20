"""Internal endpoints used by nextcloud-mcp-guard. Not published on the public vhost."""

from __future__ import annotations

import hmac
import json

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from nextcloud_app.mcp_guard import (
    evaluate_mutating_call,
    find_open_document,
    normalize_nextcloud_path,
    resolve_audit_user,
    write_audit_log,
)
from nextcloud_app.models import ProjectAiFileAuditLog


def _token_ok(request) -> bool:
    expected = str(getattr(settings, "MCP_GUARD_INTERNAL_TOKEN", "") or "")
    if not expected:
        return False
    got = str(request.headers.get("X-Mcp-Guard-Token") or "")
    if not got:
        auth = str(request.headers.get("Authorization") or "")
        if auth.lower().startswith("bearer "):
            got = auth[7:].strip()
    if not got or len(got) != len(expected):
        return False
    return hmac.compare_digest(got, expected)


def _deny():
    return JsonResponse({"ok": False, "error": "forbidden"}, status=403)


def _body(request) -> dict:
    if not request.body:
        return {}
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


@csrf_exempt
@require_GET
def onlyoffice_lock_status(request):
    if not _token_ok(request):
        return _deny()
    path = normalize_nextcloud_path(request.GET.get("path") or "")
    opened = find_open_document(path) if path else None
    return JsonResponse(
        {
            "ok": True,
            "path": path,
            "open": opened is not None,
            "workspace_id": getattr(opened, "workspace_id", None),
        }
    )


@csrf_exempt
@require_POST
def evaluate_mcp_write(request):
    if not _token_ok(request):
        return _deny()
    payload = _body(request)
    tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
    arguments = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
    decision = evaluate_mutating_call(tool_name, arguments)
    user = resolve_audit_user(
        user_id=payload.get("user_id"),
        username=str(payload.get("username") or ""),
        nextcloud_user_id=str(payload.get("nextcloud_user_id") or ""),
    )
    status = str(payload.get("status") or decision["status"])
    if payload.get("record_audit", True) and not decision.get("passthrough"):
        write_audit_log(
            tool_name=tool_name,
            status=status,
            path=str(payload.get("path") or decision.get("path") or ""),
            user=user,
            detail=str(payload.get("detail") or decision.get("message") or ""),
        )
    return JsonResponse({"ok": True, **decision})


@csrf_exempt
@require_POST
def record_mcp_audit(request):
    if not _token_ok(request):
        return _deny()
    payload = _body(request)
    user = resolve_audit_user(
        user_id=payload.get("user_id"),
        username=str(payload.get("username") or ""),
        nextcloud_user_id=str(payload.get("nextcloud_user_id") or ""),
    )
    row = write_audit_log(
        tool_name=str(payload.get("tool_name") or payload.get("tool") or ""),
        status=str(payload.get("status") or ProjectAiFileAuditLog.STATUS_ERROR),
        path=str(payload.get("path") or ""),
        user=user,
        detail=str(payload.get("detail") or ""),
    )
    return JsonResponse({"ok": True, "id": row.pk, "status": row.status})
