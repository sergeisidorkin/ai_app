"""Call the root OpenCode helper. Gunicorn never talks to the Docker socket."""

from __future__ import annotations

import json
import subprocess
from typing import Any

from django.conf import settings


class OpenCodeCtlError(RuntimeError):
    pass


def _script() -> str:
    return str(getattr(settings, "AI_CONSOLE_CTL_SCRIPT", "") or "/opt/opencode/opencode-ctl.sh")


def _command(args: list[str]) -> list[str]:
    script = _script()
    if getattr(settings, "AI_CONSOLE_CTL_SUDO", True):
        return ["sudo", "-n", script, *args]
    return ["bash", script, *args]


def run_ctl(args: list[str], *, stdin: str | None = None, timeout: float | None = None) -> str:
    timeout = float(
        timeout
        if timeout is not None
        else getattr(settings, "AI_CONSOLE_CTL_TIMEOUT", 30) or 30
    )
    try:
        completed = subprocess.run(
            _command(args),
            input=stdin,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OpenCodeCtlError("Не удалось вызвать оркестратор персональной консоли.") from exc
    if completed.returncode != 0:
        raise OpenCodeCtlError("Оркестратор персональной консоли вернул ошибку.")
    return completed.stdout or ""


def _start_timeout() -> float:
    configured = float(getattr(settings, "AI_CONSOLE_CTL_TIMEOUT", 30) or 30)
    return max(60.0, configured)


def ensure_container(user_id: int, slot: int, descriptor: dict[str, Any]) -> None:
    payload = json.dumps(descriptor, ensure_ascii=False)
    run_ctl(["ensure", str(int(user_id)), str(int(slot))], stdin=payload, timeout=_start_timeout())


def sync_mounts(user_id: int, descriptor: dict[str, Any]) -> None:
    payload = json.dumps(descriptor, ensure_ascii=False)
    run_ctl(["sync-mounts", str(int(user_id))], stdin=payload, timeout=_start_timeout())


def touch_container(user_id: int) -> None:
    run_ctl(["touch", str(int(user_id))], timeout=10)


def stop_container(user_id: int) -> None:
    run_ctl(["stop", str(int(user_id))], timeout=30)


def set_container_internet(user_id: int, enabled: bool) -> None:
    run_ctl(
        ["set-internet", str(int(user_id)), "on" if enabled else "off"],
        timeout=20,
    )


def container_status(user_id: int) -> dict[str, Any]:
    raw = run_ctl(["status", str(int(user_id))], timeout=15).strip() or "{}"
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OpenCodeCtlError("Оркестратор вернул неверный статус контейнера.") from exc
    if not isinstance(body, dict):
        raise OpenCodeCtlError("Оркестратор вернул неверный статус контейнера.")
    return body


def container_is_running(user_id: int) -> bool:
    return str(container_status(user_id).get("state") or "") == "running"


def container_is_ready(user_id: int) -> bool:
    body = container_status(user_id)
    return str(body.get("state") or "") == "running" and bool(body.get("current"))


def list_drafts(user_id: int) -> list[str]:
    raw = run_ctl(["list-drafts", str(int(user_id))], timeout=15).strip() or "[]"
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OpenCodeCtlError("Не удалось прочитать список черновиков.") from exc
    if not isinstance(body, list):
        raise OpenCodeCtlError("Не удалось прочитать список черновиков.")
    return [str(item) for item in body if str(item).strip()]


def write_live_context(user_id: int, file_key: str, text: str) -> None:
    run_ctl(
        ["write-live-context", str(int(user_id)), str(file_key)],
        stdin=text or "",
        timeout=15,
    )


def read_draft(user_id: int, name: str) -> bytes:
    script_args = ["read-draft", str(int(user_id)), str(name)]
    timeout = 30
    try:
        completed = subprocess.run(
            _command(script_args),
            check=False,
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OpenCodeCtlError("Не удалось прочитать черновик.") from exc
    if completed.returncode != 0:
        raise OpenCodeCtlError("Не удалось прочитать черновик.")
    return completed.stdout or b""
