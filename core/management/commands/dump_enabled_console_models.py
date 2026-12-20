"""Print the admin-enabled console model aliases as JSON."""

import json

from django.core.management.base import BaseCommand

from core.console_models import dump_enabled_payload


class Command(BaseCommand):
    help = "Print enabled personal-console model aliases as JSON."

    def handle(self, *args, **options):
        self.stdout.write(json.dumps(dump_enabled_payload(), ensure_ascii=False))
