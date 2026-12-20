"""Enqueue 👎 feedback traces into a Langfuse annotation queue. Human review happens in the Langfuse UI."""
from django.core.management.base import BaseCommand

from llm.models import AnswerFeedback
from llm.service import langfuse_tracing, llmops_eval


class Command(BaseCommand):
    help = "Add 👎 feedback traces with trace_id to a Langfuse annotation queue (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--queue", default=llmops_eval.DEFAULT_QUEUE, help="Annotation queue name")
        parser.add_argument("--dry-run", action="store_true", help="Print candidates without writing to Langfuse")

    def handle(self, *args, **options):
        metas = (row.metadata for row in AnswerFeedback.objects.filter(rating="down").order_by("id"))
        traces = list(dict.fromkeys(
            tid for meta in metas if isinstance(meta, dict) and isinstance((tid := meta.get("trace_id")), str) and tid
        ))
        if options["dry_run"]:
            self.stdout.write(f"dry-run: {len(traces)} traces would be queued to {options['queue']}")
            return
        if not langfuse_tracing.configured():
            self.stdout.write("langfuse not configured; skipped")
            return
        lf = langfuse_tracing.client()
        added = llmops_eval.enqueue(lf, llmops_eval._queue(lf, options["queue"]), traces)
        self.stdout.write(f"queued {added} traces to {options['queue']}")
