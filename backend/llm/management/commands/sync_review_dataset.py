"""Copy human-reviewed annotation-queue traces into a Langfuse dataset. Never writes expected_output."""
from django.core.management.base import BaseCommand, CommandError

from llm.models import AnswerFeedback
from llm.service import langfuse_tracing, llmops_eval

DEFAULT_DATASET = "kbo-feedback-reviewed"


class Command(BaseCommand):
    help = "Upsert human-reviewed traces into a Langfuse dataset (no expected_output)"

    def add_arguments(self, parser):
        parser.add_argument("--queue", default=llmops_eval.DEFAULT_QUEUE, help="Annotation queue name")
        parser.add_argument("--dataset", default=DEFAULT_DATASET, help="Langfuse dataset name")

    def handle(self, *args, **options):
        try:
            llmops_eval.check_dataset_name(options["dataset"])
        except llmops_eval.LlmopsEvalError as exc:
            raise CommandError(str(exc)) from exc
        if not langfuse_tracing.configured():
            self.stdout.write("langfuse not configured; skipped")
            return
        lf = langfuse_tracing.client()
        queue = llmops_eval.find_queue(lf, options["queue"])
        if queue is None:
            self.stdout.write(f"queue {options['queue']} not found")
            return
        synced = 0
        for trace_id in sorted(llmops_eval.queued_trace_ids(lf, queue.id)):
            if not AnswerFeedback.objects.filter(metadata__trace_id=trace_id).exists():
                continue
            try:
                llmops_eval.add_dataset_item(None, options["dataset"], trace_id, queue=queue)
            except llmops_eval.LlmopsEvalError as exc:
                if exc.status != 400:  # 400: no review verdict yet
                    raise
                continue
            synced += 1
        self.stdout.write(f"synced {synced} reviewed items to {options['dataset']}")
