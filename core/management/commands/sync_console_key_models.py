"""Set each personal-console virtual key allow-list to the enabled model set."""

from django.core.management.base import BaseCommand, CommandError

from core.console_models import ConsoleModelsError, sync_console_key_models


class Command(BaseCommand):
    help = "Update LiteLLM virtual key model allow-lists to the enabled console set."

    def handle(self, *args, **options):
        try:
            updated = sync_console_key_models()
        except ConsoleModelsError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"updated_keys={updated}")
