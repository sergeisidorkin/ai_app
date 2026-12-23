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
TEXT_ENDED = "session.text.ended"
REASONING_DELTA = "session.reasoning.delta"
REASONING_ENDED = "session.reasoning.ended"
DONE_TYPES = {
    "session.execution.succeeded",
    "session.execution.failed",
    "session.execution.interrupted",
}
STREAM_TYPES = (
    TEXT_DELTA,
    TEXT_ENDED,
    "session.text.started",
    REASONING_DELTA,
    REASONING_ENDED,
    "session.reasoning.started",
    "session.execution.started",
    "session.execution.succeeded",
    "session.execution.failed",
    "session.execution.interrupted",
    "session.step.started",
    "session.step.ended",
    "session.step.failed",
    "session.tool.input.started",
    "session.tool.called",
    "session.tool.success",
    "session.tool.failed",
    "session.retry.scheduled",
    "permission.asked",
)


class OpenCodeClientError(RuntimeError):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


class OpenCodeSessionMissing(OpenCodeClientError):
    def __init__(self, session_id=""):
        super().__init__("Сессия персональной консоли больше не существует.", 404)
        self.session_id = str(session_id or "")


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

    def _request(self, method: str, path: str, payload=None, timeout=None):
        kwargs = {
            "auth": self._auth(),
            "timeout": self.timeout if timeout is None else timeout,
        }
        if payload is not None:
            kwargs["json"] = payload
        try:
            return self.http.request(method, self._url(path), **kwargs)
        except requests.RequestException as exc:
            raise OpenCodeClientError("Персональная консоль OpenCode недоступна.") from exc

    def _json(self, method: str, path: str, payload=None, timeout=None):
        response = self._request(method, path, payload=payload, timeout=timeout)
        if response.status_code >= 400:
            raise OpenCodeClientError(
                "Персональная консоль OpenCode вернула ошибку.",
                response.status_code,
            )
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
        self.ensure_session_model(session_id)
        return session_id

    def get_session(self, session_id: str) -> dict[str, Any]:
        try:
            body = self._json("GET", f"/api/session/{session_id}")
        except OpenCodeClientError as exc:
            if exc.status == 404:
                raise OpenCodeSessionMissing(session_id) from exc
            raise
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        return data if isinstance(data, dict) else {}

    def default_model(self) -> dict[str, str]:
        body = self._json("GET", "/api/model/default")
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        model_id = str((data or {}).get("id") or (data or {}).get("modelID") or "").strip()
        provider_id = str((data or {}).get("providerID") or "").strip()
        if not model_id or not provider_id:
            raise OpenCodeClientError("В персональной консоли нет доступной модели.")
        return {"id": model_id, "providerID": provider_id}

    def list_models(self) -> list[dict[str, Any]]:
        body = self._json("GET", "/api/model", timeout=60)
        data = body.get("data")
        if isinstance(data, dict):
            rows = list(data.values())
        elif isinstance(data, list):
            rows = data
        else:
            rows = []
        models = []
        for row in rows:
            item = _public_model(row)
            if item:
                models.append(item)
        models.sort(key=lambda item: (item["providerName"].lower(), item["name"].lower(), item["id"]))
        return models

    def switch_model(self, session_id: str, model: dict[str, str] | None = None) -> None:
        self._json(
            "POST",
            f"/api/session/{session_id}/model",
            {"model": model or self.default_model()},
        )

    def ensure_session_model(self, session_id: str) -> None:
        current = self.get_session(session_id).get("model")
        if isinstance(current, dict):
            model_id = str(current.get("id") or current.get("modelID") or "").strip()
            provider_id = str(current.get("providerID") or "").strip()
            if model_id and provider_id:
                return
        self.switch_model(session_id)

    def prompt(self, session_id: str, text: str) -> None:
        self._json("POST", f"/api/session/{session_id}/prompt", {"text": text})

    def interrupt(self, session_id: str) -> None:
        self._json("POST", f"/api/session/{session_id}/interrupt", {})

    def list_mcp_servers(self) -> list[dict[str, Any]]:
        body = self._json("GET", "/api/mcp")
        rows = body.get("data")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
        servers = []
        source = rows if isinstance(rows, dict) else body
        if not isinstance(source, dict):
            return []
        for name, value in source.items():
            if name in {"location", "data"}:
                continue
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("name", name)
                servers.append(item)
        return servers

    def mcp_server_status(self, name: str) -> str:
        wanted = str(name or "").strip()
        for row in self.list_mcp_servers():
            if str(row.get("name") or "").strip() != wanted:
                continue
            status = row.get("status")
            if isinstance(status, dict):
                return str(status.get("status") or "").strip()
            return str(status or "").strip()
        return ""

    def add_mcp_server(self, name: str, config: dict[str, Any]) -> None:
        self._json(
            "PUT",
            f"/api/experimental/mcp/{name}",
            {"config": config},
        )

    def connect_mcp_server(self, name: str) -> None:
        self._json("POST", f"/api/experimental/mcp/{name}/connect")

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
        # OpenCode serves UTF-8 SSE without a charset. requests then
        # defaults to ISO-8859-1 and turns Russian into mojibake.
        response.encoding = "utf-8"
        return response

    def iter_events(self, session_id: str, response=None) -> Iterator[dict[str, Any]]:
        own = response is None
        if own:
            response = self.open_event_stream()
        try:
            for raw in response.iter_lines(decode_unicode=False):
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


def provider_label(provider_id: str) -> str:
    cleaned = str(provider_id or "").strip()
    if cleaned == "corporate-gateway":
        return "Corporate gateway"
    return cleaned.replace("-", " ").replace("_", " ")


def _public_model(row) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    if row.get("enabled") is False:
        return None
    status = str(row.get("status") or "active").strip().lower()
    if status not in {"", "active"}:
        return None
    model_id = str(row.get("id") or row.get("modelID") or "").strip()
    provider_id = str(row.get("providerID") or "").strip()
    if not model_id or not provider_id:
        return None
    variants = []
    raw_variants = row.get("variants")
    if isinstance(raw_variants, list):
        for item in raw_variants:
            if isinstance(item, dict):
                variant_id = str(item.get("id") or "").strip()
            else:
                variant_id = str(item or "").strip()
            if variant_id and variant_id not in variants:
                variants.append(variant_id)
    return {
        "id": model_id,
        "name": str(row.get("name") or model_id).strip() or model_id,
        "providerID": provider_id,
        "providerName": provider_label(provider_id),
        "variants": variants,
    }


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


def session_is_busy(session: dict[str, Any] | None) -> bool:
    data = session if isinstance(session, dict) else {}
    times = data.get("time") if isinstance(data.get("time"), dict) else {}
    try:
        busy = int(times.get("busy") or 0)
    except (TypeError, ValueError):
        busy = 0
    try:
        idle = int(times.get("idle") or 0)
    except (TypeError, ValueError):
        idle = 0
    if busy or idle:
        return busy > idle
    outcome = str(data.get("outcome") or "").strip().lower()
    if outcome in {"succeeded", "failed", "interrupted", "cancelled", "canceled", "error"}:
        return False
    return True


def event_belongs_to_session(event: dict[str, Any], session_id: str) -> bool:
    wanted = str(session_id or "")
    if not wanted:
        return False
    found = _session_id_from(event)
    return not found or found == wanted


def event_text_delta(event: dict[str, Any]) -> str:
    if str(event.get("type") or "") != TEXT_DELTA:
        return ""
    return _event_chunk(event, ("delta", "text", "content"))


def event_text_ended(event: dict[str, Any]) -> str:
    if str(event.get("type") or "") != TEXT_ENDED:
        return ""
    return _event_chunk(event, ("text", "content", "delta"))


def event_reasoning_delta(event: dict[str, Any]) -> str:
    if str(event.get("type") or "") != REASONING_DELTA:
        return ""
    return _event_chunk(event, ("delta", "text", "content"))


def event_reasoning_ended(event: dict[str, Any]) -> str:
    if str(event.get("type") or "") != REASONING_ENDED:
        return ""
    return _event_chunk(event, ("text", "content", "delta"))


def event_status_text(event: dict[str, Any]) -> str:
    kind = str(event.get("type") or "")
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    tool = str(data.get("name") or data.get("tool") or "").strip()
    labels = {
        "session.execution.started": "Консоль приняла запрос.",
        "session.step.started": "Модель начала ответ.",
        "session.reasoning.started": "Модель размышляет.",
        "session.text.started": "Модель пишет ответ.",
        "session.step.ended": "Шаг модели завершён.",
        "session.step.failed": "Шаг модели завершился с ошибкой.",
        "session.retry.scheduled": "Консоль повторяет запрос к модели.",
        "permission.asked": "Консоль запросила подтверждение. Откройте этот же чат в полной консоли.",
    }
    if kind in labels:
        return labels[kind]
    if kind == "session.tool.input.started":
        return f"Консоль вызывает инструмент {tool}." if tool else "Консоль вызывает инструмент."
    if kind == "session.tool.called":
        return f"Инструмент {tool} выполняется." if tool else "Инструмент выполняется."
    if kind == "session.tool.success":
        return f"Инструмент {tool} завершён." if tool else "Инструмент завершён."
    if kind == "session.tool.failed":
        return f"Инструмент {tool} завершился с ошибкой." if tool else "Инструмент завершился с ошибкой."
    return ""


def _event_chunk(event: dict[str, Any], keys: tuple[str, ...]) -> str:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    for source in (data, event):
        for key in keys:
            value = source.get(key)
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
                kind = str(part.get("type") or "text")
                if kind != "text":
                    continue
                text = part.get("text") or part.get("content") or ""
                if isinstance(text, str):
                    chunks.append(text)
        return "".join(chunks)
    return ""
