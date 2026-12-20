"""Cluster recent thumbs-down / JEV-reject / error questions and cache the result."""
from django.core.management.base import BaseCommand, CommandError

from llm.service import langfuse_admin, llmops_ops


class Command(BaseCommand):
    help = "Cluster LLMOps problem questions and cache the result."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="period_from", default="")
        parser.add_argument("--to", dest="period_to", default="")
        parser.add_argument("--limit", type=int, default=llmops_ops.DEFAULT_N)
        parser.add_argument("--embed", action="store_true")

    def handle(self, *args, **options):
        params = {"limit": options["limit"], "embed": "1" if options["embed"] else ""}
        if options["period_from"]:
            params["from"] = options["period_from"]
        if options["period_to"]:
            params["to"] = options["period_to"]
        try:
            payload = llmops_ops.topics(params, refresh=True)
        except (llmops_ops.OpsError, langfuse_admin.LangfuseAdminError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"method={payload['method']} count={payload['count']} clusters={len(payload['clusters'])}")
