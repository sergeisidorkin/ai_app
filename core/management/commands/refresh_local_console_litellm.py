"""Point local personal-console credentials at the current LiteLLM gateway.

The local OpenRouter stand moves console traffic to 127.0.0.1:4010. Django
must issue and keep keys against that same gateway. Production refuses this
command because master-key fallback stays off.
"""

from urllib.parse import urlparse

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.ai_console.service import AiConsoleError, refresh_local_console_gateway_keys


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class Command(BaseCommand):
    help = "Reissue local console LiteLLM keys that the current gateway rejects."

    def handle(self, *args, **options):
        if not getattr(settings, "DEBUG", False):
            raise CommandError("Local LiteLLM key refresh is allowed only when DEBUG is true.")
        if not getattr(settings, "AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK", False):
            raise CommandError("Local LiteLLM key refresh requires the local master-key fallback.")
        host = (urlparse(str(getattr(settings, "LITELLM_BASE_URL", "") or "")).hostname or "").strip().lower()
        if host not in LOOPBACK_HOSTS:
            raise CommandError("Local LiteLLM key refresh requires a loopback LITELLM_BASE_URL.")
        try:
            refreshed = refresh_local_console_gateway_keys()
        except AiConsoleError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"refreshed_keys={refreshed}")
