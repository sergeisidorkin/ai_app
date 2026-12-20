"""LiteLLM Proxy management client for virtual keys and budgets.

Django talks to the loopback gateway (`LITELLM_BASE_URL`, default
``http://127.0.0.1:4000``) with ``LITELLM_MASTER_KEY``. Provider master keys
never enter this process: they stay in ``/opt/litellm/litellm.env``.

The raw virtual key is returned only to the caller. Errors never include
master or virtual key values.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

import requests
from django.conf import settings


_ALIAS_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class LiteLLMError(RuntimeError):
    pass


def litellm_user_id(user) -> str:
    return f"ai_app_u_{user.pk}"


def litellm_key_alias(user) -> str:
    username = _ALIAS_SAFE.sub("-", str(getattr(user, "username", "") or "")).strip("-")
    alias = f"u-{user.pk}-{username}" if username else f"u-{user.pk}"
    return alias[:255]


def _setting(name, default=""):
    value = getattr(settings, name, default)
    if value is None:
        return default
    return value


class LiteLLMClient:
    def __init__(self, base_url=None, master_key=None, timeout=None, http=None):
        raw_url = base_url if base_url is not None else _setting("LITELLM_BASE_URL", "")
        self.base_url = str(raw_url or "").rstrip("/")
        self.master_key = (
            master_key if master_key is not None else _setting("LITELLM_MASTER_KEY", "")
        )
        self.timeout = float(
            timeout if timeout is not None else _setting("LITELLM_TIMEOUT", 30) or 30
        )
        self.http = http or requests.Session()

    def is_configured(self) -> bool:
        return bool(self.base_url and str(self.master_key or "").strip())

    def generate_key(
        self,
        *,
        user_id,
        key_alias="",
        max_budget=None,
        budget_duration=None,
        rpm_limit=None,
        tpm_limit=None,
        models=None,
        metadata=None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"user_id": str(user_id)}
        if key_alias:
            payload["key_alias"] = str(key_alias)
        budget = (
            max_budget
            if max_budget is not None
            else _setting("LITELLM_DEFAULT_MAX_BUDGET", 25)
        )
        if budget is not None and budget != "":
            payload["max_budget"] = float(budget)
        duration = (
            budget_duration
            if budget_duration is not None
            else _setting("LITELLM_DEFAULT_BUDGET_DURATION", "30d")
        )
        if duration:
            payload["budget_duration"] = str(duration)
        rpm = (
            rpm_limit
            if rpm_limit is not None
            else _setting("LITELLM_DEFAULT_RPM_LIMIT", 30)
        )
        if rpm not in (None, ""):
            payload["rpm_limit"] = int(rpm)
        tpm = (
            tpm_limit if tpm_limit is not None else _setting("LITELLM_DEFAULT_TPM_LIMIT", 0)
        )
        if tpm not in (None, "", 0, "0"):
            payload["tpm_limit"] = int(tpm)
        model_list = models if models is not None else _setting("LITELLM_DEFAULT_MODELS", [])
        if model_list:
            payload["models"] = [str(item) for item in model_list if str(item).strip()]
        if metadata:
            payload["metadata"] = dict(metadata)
        body = self._request("POST", "/key/generate", json=payload)
        key = str(body.get("key") or "").strip()
        if not key:
            raise LiteLLMError("LiteLLM не вернул виртуальный ключ.")
        return body

    def generate_user_key(self, user, **kwargs) -> dict[str, Any]:
        kwargs.setdefault("user_id", litellm_user_id(user))
        kwargs.setdefault("key_alias", litellm_key_alias(user))
        return self.generate_key(**kwargs)

    def block_key(self, key) -> dict[str, Any]:
        token = str(key or "").strip()
        if not token:
            raise LiteLLMError("Не задан виртуальный ключ для блокировки.")
        return self._request("POST", "/key/block", json={"key": token}, redact=(token,))

    def unblock_key(self, key) -> dict[str, Any]:
        token = str(key or "").strip()
        if not token:
            raise LiteLLMError("Не задан виртуальный ключ для разблокировки.")
        return self._request("POST", "/key/unblock", json={"key": token}, redact=(token,))

    def delete_key(self, key) -> dict[str, Any]:
        token = str(key or "").strip()
        if not token:
            raise LiteLLMError("Не задан виртуальный ключ для удаления.")
        return self._request("POST", "/key/delete", json={"keys": [token]}, redact=(token,))

    def update_key(
        self,
        key,
        *,
        max_budget=None,
        budget_duration=None,
        rpm_limit=None,
        models=None,
    ) -> dict[str, Any]:
        token = str(key or "").strip()
        if not token:
            raise LiteLLMError("Не задан виртуальный ключ для обновления.")
        payload: dict[str, Any] = {"key": token}
        if max_budget is not None and max_budget != "":
            payload["max_budget"] = float(max_budget)
        if budget_duration:
            payload["budget_duration"] = str(budget_duration)
        if rpm_limit not in (None, ""):
            payload["rpm_limit"] = int(rpm_limit)
        if models is not None:
            payload["models"] = [str(item) for item in models if str(item).strip()]
        return self._request("POST", "/key/update", json=payload, redact=(token,))

    def key_info(self, key) -> dict[str, Any]:
        token = str(key or "").strip()
        if not token:
            raise LiteLLMError("Не задан виртуальный ключ для запроса сведений.")
        return self._request("GET", "/key/info", params={"key": token}, redact=(token,))

    def health(self) -> bool:
        if not self.base_url:
            raise LiteLLMError("Не задан LITELLM_BASE_URL.")
        if not str(self.master_key or "").strip():
            raise LiteLLMError("Не задан LITELLM_MASTER_KEY.")
        last_error = None
        for path in ("/health/liveliness", "/health"):
            url = urljoin(self.base_url + "/", path.lstrip("/"))
            try:
                response = self.http.request(
                    "GET",
                    url,
                    headers=self._headers(),
                    timeout=self.timeout,
                )
            except requests.RequestException:
                raise LiteLLMError(
                    "LiteLLM недоступен: соединение прервано или истекло время ожидания."
                ) from None
            if response.status_code < 400:
                return True
            last_error = LiteLLMError(self._error_message(response))
            if response.status_code != 404:
                raise last_error
        if last_error is not None:
            raise last_error
        raise LiteLLMError("LiteLLM не ответил на проверку состояния.")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.master_key}",
            "Content-Type": "application/json",
        }

    def _request(self, method, path, *, json=None, params=None, redact=()) -> dict[str, Any]:
        if not self.base_url:
            raise LiteLLMError("Не задан LITELLM_BASE_URL.")
        if not str(self.master_key or "").strip():
            raise LiteLLMError("Не задан LITELLM_MASTER_KEY.")
        url = urljoin(self.base_url + "/", path.lstrip("/"))
        try:
            response = self.http.request(
                method,
                url,
                headers=self._headers(),
                json=json,
                params=params,
                timeout=self.timeout,
            )
        except requests.RequestException:
            # Requests puts the full URL into the exception text. key_info()
            # sends the virtual key as a query parameter, so the cause must
            # not stay attached to the sanitized error.
            raise LiteLLMError(
                "LiteLLM недоступен: соединение прервано или истекло время ожидания."
            ) from None
        if response.status_code >= 400:
            raise LiteLLMError(self._error_message(response, extra_secrets=redact))
        if not response.content:
            return {}
        try:
            body = response.json()
        except ValueError as exc:
            raise LiteLLMError("LiteLLM вернул не JSON.") from exc
        if not isinstance(body, dict):
            raise LiteLLMError("LiteLLM вернул неожиданный ответ.")
        return body

    def _error_message(self, response, extra_secrets=()) -> str:
        detail = ""
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message") or error.get("detail") or "")
            elif error:
                detail = str(error)
            elif body.get("detail"):
                detail = str(body.get("detail"))
            elif body.get("message"):
                detail = str(body.get("message"))
        detail = self._redact(detail, extra_secrets=extra_secrets)
        if detail:
            return f"LiteLLM вернул HTTP {response.status_code}: {detail}"
        return f"LiteLLM вернул HTTP {response.status_code}."

    def _redact(self, text: str, extra_secrets=()) -> str:
        redacted = str(text or "")
        secrets = [str(self.master_key or "").strip(), *[str(item or "").strip() for item in extra_secrets]]
        for secret in secrets:
            if secret:
                redacted = redacted.replace(secret, "[redacted]")
        return redacted
