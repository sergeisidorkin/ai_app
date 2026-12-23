"""Restore Nextcloud MCP on personal consoles that are already running.

The command never prints OpenCode passwords or MCP tokens.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from core.ai_console.mcp import restore_running_console_mcp


class Command(BaseCommand):
    help = "Connect Nextcloud MCP on running personal consoles when the connection is missing."

    def handle(self, *args, **options):
        reports = restore_running_console_mcp()
        if not reports:
            self.stdout.write("no running personal consoles")
            return
        for line in reports:
            self.stdout.write(line)
