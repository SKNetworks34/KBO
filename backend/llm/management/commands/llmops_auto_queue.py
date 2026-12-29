from django.core.management.base import BaseCommand

from llm.service import llmops_eval


class Command(BaseCommand):
    help = "Enqueue traces matching auto-queue rules (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--queue", default="feedback-review")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        result = llmops_eval.auto_queue(dry_run=options["dry_run"], queue_name=options["queue"])
        prefix = "dry-run: " if options["dry_run"] else ""
        self.stdout.write(
            f"{prefix}candidates {result['unique']} added {result['added']} p95 {result['p95_ms']} truncated {result['truncated']}"
        )
        if "jev_pick" in result:
            self.stdout.write("jev_pick " + " ".join(f"{key} {value}" for key, value in result["jev_pick"].items()))
