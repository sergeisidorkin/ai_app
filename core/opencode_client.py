"""OpenCode v2.6 OpenAPI 3.1 client for a personal console.

The server listens on loopback. Django authenticates with HTTP Basic
``opencode:<password>``. ``POST /api/session`` creates a session at
``location.directory``. ``POST /api/session/{id}/prompt`` only enqueues the
message. Token text arrives later on ``GET /api/event`` as SSE frames.
"""

from __future__ import annotations

import json
from typing import Any, Iterator
from urllib.parse import urlencode

import requests

TEXT_DELTA = "session.text.delta"
DONE_TYPES = {
    "session.execution.succeeded",
    "session.execution.failed",
    "session.execution.interrupted",
}
STREAM_TYPES = (
    TEXT_DELTA,
    "session.execution.started",
    "session.execution.succeeded",
    "session.execution.failed",
    "session.execution.interrupted",
    "session.step.started",
    "session.step.ended",
    "permission.asked",
)


class OpenCodeClientError(RuntimeError):
    pass


class OpenCodeClient:
    def __init__(self, base_url: str, password: str, http=None, timeout: float = 30):
        self.base_url = str(base_url or "").rstrip("/")
        self.password = str(password or "")
        self.http = http or requests
        self.timeout = timeout

    def _auth(self):
        return ("opencode", self.password)

    def _url(self, path: str) -> str:
        return self.base_url + path

    def _json(self, method: str, path: str, payload=None, timeout=None):
        try:
            response = self.http.request(
                method,
                self._url(path),
                json=payload,
                auth=self._auth(),
                timeout=self.timeout if timeout is None else timeout,
            )
        except requests.RequestException as exc:
            raise OpenCodeClientError("Персональная консоль OpenCode недоступна.") from exc
        if response.status_code >= 400:
            raise OpenCodeClientError("Персональная консоль OpenCode вернула ошибку.")
        if response.status_code == 204 or not getattr(response, "content", b""):
            return {}
        try:
            body = response.json()
        except ValueError as exc:
            raise OpenCodeClientError("Персональная консоль OpenCode вернула не JSON.") from exc
        if not isinstance(body, dict):
            raise OpenCodeClientError("Персональная консоль OpenCode вернула не JSON.")
        return body

    def create_session(self, directory: str, title: str = "") -> str:
        payload: dict[str, Any] = {"location": {"directory": directory}}
        if title:
            payload["title"] = title
        body = self._json("POST", "/api/session", payload)
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        session_id = str((data or {}).get("id") or "").strip()
        if not session_id:
            raise OpenCodeClientError("OpenCode не вернул идентификатор сессии.")
        return session_id

    def prompt(self, session_id: str, text: str) -> None:
        self._json("POST", f"/api/session/{session_id}/prompt", {"text": text})

    def interrupt(self, session_id: str) -> None:
        self._json("POST", f"/api/session/{session_id}/interrupt", {})

    def latest_assistant_text(self, session_id: str) -> str:
        query = urlencode({"type": "assistant", "order": "desc", "limit": "1"})
        body = self._json("GET", f"/api/session/{session_id}/message?{query}")
        rows = body.get("data")
        if not isinstance(rows, list) or not rows:
            return ""
        return _message_text(rows[0])

    def open_event_stream(self):
        query = urlencode([("types", item) for item in STREAM_TYPES])
        try:
            response = self.http.get(
                self._url("/api/event?" + query),
                auth=self._auth(),
                stream=True,
                timeout=(5, 300),
                headers={"Accept": "text/event-stream"},
            )
        except requests.RequestException as exc:
            raise OpenCodeClientError("Поток OpenCode недоступен.") from exc
        if response.status_code >= 400:
            close = getattr(response, "close", None)
            if close:
                close()
            raise OpenCodeClientError("Поток OpenCode вернул ошибку.")
        return response

    def iter_events(self, session_id: str, response=None) -> Iterator[dict[str, Any]]:
        own = response is None
        if own:
            response = self.open_event_stream()
        try:
            for raw in response.iter_lines(decode_unicode=True):
                event = parse_sse_data(raw)
                if event is None:
                    continue
                if not event_belongs_to_session(event, session_id):
                    continue
                yield event
                if str(event.get("type") or "") in DONE_TYPES:
                    return
        finally:
            close = getattr(response, "close", None)
            if close:
                close()


def parse_sse_data(raw) -> dict[str, Any] | None:
    if raw is None:
        return None
    line = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    line = line.strip()
    if not line or line.startswith(":") or not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if not payload:
        return None
    try:
        event = json.loads(payload)
    except json.JSONDecodeError:
        return None
    return event if isinstance(event, dict) else None


def event_belongs_to_session(event: dict[str, Any], session_id: str) -> bool:
    wanted = str(session_id or "")
    if not wanted:
        return False
    found = _session_id_from(event)
    return not found or found == wanted


def event_text_delta(event: dict[str, Any]) -> str:
    if str(event.get("type") or "") != TEXT_DELTA:
        return ""
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    for key in ("delta", "text", "content"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _session_id_from(event: dict[str, Any]) -> str:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    for source in (event, data):
        for key in ("sessionID", "sessionId", "session_id"):
            value = str(source.get(key) or "").strip()
            if value:
                return value
    return ""


def _message_text(row) -> str:
    if not isinstance(row, dict):
        return ""
    for key in ("text", "content"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value
    parts = row.get("parts") or row.get("content")
    if isinstance(parts, list):
        chunks = []
        for part in parts:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict):
                text = part.get("text") or part.get("content") or ""
                if isinstance(text, str):
                    chunks.append(text)
        return "".join(chunks)
    return ""
