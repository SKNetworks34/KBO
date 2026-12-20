"""Evaluate LLMOps alert rules and POST Slack-compatible webhooks."""
from django.core.management.base import BaseCommand, CommandError

from llm.service import langfuse_admin, llmops_ops


class Command(BaseCommand):
    help = "Evaluate enabled LLMOps alert rules and send webhooks."

    def handle(self, *args, **options):
        try:
            rows = llmops_ops.run_alerts()
        except langfuse_admin.LangfuseAdminError as exc:
            raise CommandError(str(exc)) from exc
        fired = sum(1 for row in rows if row.get("fired"))
        failed = sum(1 for row in rows if row.get("error"))
        self.stdout.write(f"rules={len(rows)} fired={fired} failed={failed}")
        if failed:
            raise CommandError(f"{failed} webhook send(s) failed")
