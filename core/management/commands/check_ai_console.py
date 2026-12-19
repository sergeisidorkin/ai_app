"""Diagnose personal AI consoles, LiteLLM spend, and container state.

The command never prints OpenCode passwords, virtual keys, or the master key.
"""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.ai_console.crypto import AiConsoleSecretError, _fernet_key_bytes
from core.ai_console.service import console_container_snapshot, console_spend_snapshot
from core.litellm_client import LiteLLMClient, LiteLLMError
from core.models import PersonalAiConsole


class Command(BaseCommand):
    help = "Check personal AI console configuration, LiteLLM spend, and container status."

    def add_arguments(self, parser):
        parser.add_argument(
            "--user-id",
            type=int,
            action="append",
            dest="user_ids",
            help="Check only selected Django user id. Can be passed multiple times.",
        )

    def handle(self, *args, **options):
        problems = []
        self._check_fernet(problems)
        self._check_ctl(problems)
        self._check_litellm(problems)

        consoles = PersonalAiConsole.objects.select_related("user").order_by("slot")
        user_ids = options.get("user_ids") or []
        if user_ids:
            consoles = consoles.filter(user_id__in=user_ids)
            missing = set(user_ids) - set(consoles.values_list("user_id", flat=True))
            for user_id in sorted(missing):
                problems.append(f"user {user_id}: console is not assigned")
                self.stdout.write(f"user {user_id}: console is not assigned")

        if not consoles.exists() and not user_ids:
            self.stdout.write("no personal consoles")

        for console in consoles:
            line, row_problems = self._console_report(console)
            self.stdout.write(line)
            problems.extend(row_problems)

        if problems:
            raise CommandError("check_ai_console found problems: " + "; ".join(problems))
        self.stdout.write(self.style.SUCCESS("check_ai_console: ok"))

    def _check_fernet(self, problems):
        try:
            _fernet_key_bytes()
        except AiConsoleSecretError as exc:
            problems.append(str(exc))
            self.stdout.write(f"fernet: {exc}")
            return
        source = "env" if str(getattr(settings, "AI_CONSOLE_FERNET_KEY", "") or "").strip() else "derived"
        self.stdout.write(f"fernet: ok ({source})")

    def _check_ctl(self, problems):
        script = str(getattr(settings, "AI_CONSOLE_CTL_SCRIPT", "") or "/opt/opencode/opencode-ctl.sh")
        path = Path(script)
        if path.is_file():
            self.stdout.write(f"ctl: ok ({script})")
            return
        problems.append(f"ctl script is missing: {script}")
        self.stdout.write(f"ctl: missing ({script})")

    def _check_litellm(self, problems):
        client = LiteLLMClient()
        if not client.is_configured():
            problems.append("LiteLLM is not configured")
            self.stdout.write("litellm: not configured")
            return
        try:
            client.health()
        except LiteLLMError as exc:
            problems.append(str(exc))
            self.stdout.write(f"litellm: {exc}")
            return
        self.stdout.write("litellm: ok")

    def _console_report(self, console):
        user = console.user
        spend = console_spend_snapshot(console)
        container = console_container_snapshot(console)
        problems = []
        if console.enabled and not getattr(user, "is_active", False):
            problems.append(f"user {user.pk}: enabled console belongs to an inactive user")
        if console.enabled and not spend.get("issued"):
            problems.append(f"user {user.pk}: LiteLLM key is not issued")
        if spend.get("error"):
            problems.append(f"user {user.pk}: {spend['error']}")
        if container.get("error"):
            problems.append(f"user {user.pk}: {container['error']}")

        spend_text = "n/a"
        if spend.get("error"):
            spend_text = spend["error"]
        elif spend.get("issued"):
            spend_value = "—" if spend.get("spend") is None else spend.get("spend")
            budget_value = "—" if spend.get("max_budget") is None else spend.get("max_budget")
            spend_text = f"{spend_value}/{budget_value}"
        container_text = container.get("error") or container.get("state") or "unknown"
        mem = container.get("mem_mb")
        uptime = container.get("uptime_sec")
        extras = []
        if mem is not None:
            extras.append(f"mem_mb={mem}")
        if uptime is not None:
            extras.append(f"uptime_sec={uptime}")
        extra_text = f" ({', '.join(extras)})" if extras else ""
        line = (
            f"user {user.pk} slot {console.slot} enabled={console.enabled} "
            f"budget={console.monthly_budget_usd} spend={spend_text} "
            f"container={container_text}{extra_text}"
        )
        return line, problems
