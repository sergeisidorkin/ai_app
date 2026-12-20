"""Import the live console model inventory into Django admin."""

from django.core.management.base import BaseCommand, CommandError

from core.console_models import ConsoleModelsError, import_inventory


class Command(BaseCommand):
    help = "Import live console models. New ids start disabled; missing ids are forced off."

    def add_arguments(self, parser):
        parser.add_argument("--inventory", default="")
        parser.add_argument("--seed", default="")

    def handle(self, *args, **options):
        try:
            result = import_inventory(
                path=options.get("inventory") or None,
                seed_file=options.get("seed") or None,
            )
        except (OSError, ValueError, ConsoleModelsError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            "live={live} created={created} updated={updated} forced_off={forced_off} enabled={enabled}".format(
                **result
            )
        )
