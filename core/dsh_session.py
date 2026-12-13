"""HTTP session API of the installed DeepSeek Harness web profile (0.1.5-rc.1).

Unary calls are POST ``{DSH_SESSION_API_URL}/api/<method>`` with a JSON envelope::

    {
      "type": "client-request",
      "rpcId": "<uuid>",
      "method": "session/create" | "session/prompt" | "session/cancel" | "session/page",
      "payload": {"args": {"request": {...}}}
    }

The host answers ``{"type": "server-response", "rpcId", "result": {"ok": true, "value": ...}}``.
Loopback is a trusted host. Authentication is the launch-token cookie: GET ``/?token=``
exchanges the token printed by ``dsh web`` for a ``Set-Cookie``, then the cookie is sent
on ``/api``. ``session/prompt`` returns when the turn is admitted, not when the model
finishes. ``session/page`` is the poll for accumulated assistant text. ``session/cancel``
aborts the active turn. Live token frames travel on the ``/api/remote.mux`` websocket;
this client polls ``session/page`` so a long search stays one session without a second
socket library.

``session/create`` takes ``cwd`` (the WebDAV mount) and an optional ``sessionId``.
``session/prompt`` content is ``[{"type": "text", "text": "..."}]`` with ``mode: "queue"``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import requests
from django.conf import settings

from core.dsh import _read_launch_url_file


class DshSessionError(RuntimeError):
    pass


def launch_token():
    raw = _read_launch_url_file((getattr(settings, "DSH_LAUNCH_URL_FILE", "") or "").strip())
    if not raw:
        raw = (getattr(settings, "DSH_BASE_URL", "") or "").strip()
    if not raw:
        return ""
    return (parse_qs(urlsplit(raw).query).get("token") or [""])[0].strip()


def assistant_text_after(records, baseline_seq):
    """Visible assistant text from session/page records newer than baseline_seq."""
    parts = []
    last_type = ""
    last_seq = int(baseline_seq or 0)
    for record in records or []:
        if not isinstance(record, dict):
            continue
        event = record.get("event") if record.get("type") == "event" else record
        if not isinstance(event, dict):
            continue
        event_type = str(event.get("type") or "")
        try:
            seq = int(event.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        if seq >= last_seq:
            last_seq = seq
            last_type = event_type or last_type
        if seq and seq <= int(baseline_seq or 0):
            continue
        if event_type != "assistant/message":
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        message = data.get("message") if isinstance(data.get("message"), dict) else data
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = str(block.get("text") or "")
                if text.strip():
                    parts.append(text)
    return "\n".join(parts).strip(), last_type, last_seq


@dataclass
class PageSnapshot:
    text: str
    last_type: str
    last_seq: int
    done: bool


class DshSessionClient:
    def __init__(self, base_url=None, http=None, token=None):
        self.base_url = (base_url if base_url is not None else getattr(settings, "DSH_SESSION_API_URL", "") or "").rstrip("/")
        self.http = http or requests.Session()
        self.token = launch_token() if token is None else token
        self._authed = False

    def ensure_auth(self):
        if self._authed:
            return
        if not self.base_url:
            raise DshSessionError("Не задан DSH_SESSION_API_URL.")
        if not self.token:
            raise DshSessionError("Нет launch-token DSH. Откройте web-профиль, чтобы он записал web-launch.url.")
        try:
            response = self.http.get(
                f"{self.base_url}/",
                params={"token": self.token},
                allow_redirects=False,
                timeout=30,
            )
        except requests.RequestException as exc:
            raise DshSessionError("DSH недоступен: соединение прервано или истекло время ожидания.") from exc
        if response.status_code not in (200, 303):
            raise DshSessionError(f"DSH не принял launch-token (HTTP {response.status_code}).")
        self._authed = True

    def _call(self, method, request):
        self.ensure_auth()
        rpc_id = str(uuid.uuid4())
        try:
            response = self.http.post(
                f"{self.base_url}/api/{method}",
                json={
                    "type": "client-request",
                    "rpcId": rpc_id,
                    "method": method,
                    "payload": {"args": {"request": request}},
                },
                timeout=120,
            )
        except requests.RequestException as exc:
            raise DshSessionError("DSH недоступен: соединение прервано или истекло время ожидания.") from exc
        if response.status_code == 401:
            raise DshSessionError("DSH отклонил сессию: нужна повторная авторизация launch-token.")
        if response.status_code >= 400:
            raise DshSessionError(f"DSH {method} вернул HTTP {response.status_code}.")
        try:
            body = response.json()
        except ValueError as exc:
            raise DshSessionError(f"DSH {method} вернул не JSON.") from exc
        if body.get("type") != "server-response" or body.get("rpcId") != rpc_id:
            raise DshSessionError(f"DSH {method} вернул чужой конверт.")
        result = body.get("result") or {}
        if not result.get("ok"):
            error = result.get("error") if isinstance(result.get("error"), dict) else {}
            message = error.get("message") or f"DSH {method} отклонён."
            raise DshSessionError(str(message))
        value = result.get("value")
        return value if isinstance(value, dict) else {}

    def create(self, cwd, session_id=""):
        request = {"cwd": cwd}
        if session_id:
            request["sessionId"] = session_id
        value = self._call("session/create", request)
        created = str(value.get("sessionId") or "").strip()
        if not created:
            raise DshSessionError("DSH не вернул sessionId.")
        return created

    def prompt(self, session_id, text):
        request_id = str(uuid.uuid4())
        self._call(
            "session/prompt",
            {
                "requestId": request_id,
                "sessionId": session_id,
                "mode": "queue",
                "content": [{"type": "text", "text": text}],
            },
        )
        return request_id

    def cancel(self, session_id):
        self._call("session/cancel", {"sessionId": session_id})

    def page(self, session_id, baseline_seq):
        through = int(getattr(settings, "DSH_SESSION_PAGE_THROUGH_SEQ", 2147483647) or 2147483647)
        value = self._call(
            "session/page",
            {
                "address": {"kind": "session", "sessionId": session_id},
                "throughSeq": through,
                "maxMessages": 80,
            },
        )
        text, last_type, last_seq = assistant_text_after(value.get("records"), baseline_seq)
        done = bool(text) and last_type == "assistant/message" and last_seq > int(baseline_seq or 0)
        return PageSnapshot(text=text, last_type=last_type, last_seq=last_seq, done=done)

    def max_seq(self, session_id):
        snapshot = self.page(session_id, 0)
        return snapshot.last_seq
