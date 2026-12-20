"""Copy human-reviewed annotation-queue traces into a Langfuse dataset. Never writes expected_output."""
from django.core.management.base import BaseCommand

from llm.models import AnswerFeedback
from llm.service import langfuse_tracing

DEFAULT_QUEUE = "feedback-review"
DEFAULT_DATASET = "kbo-feedback-reviewed"
SCORE_NAME = "review_verdict"


def _queue(lf, name):
    for queue in langfuse_tracing.paged(lambda page, limit: lf.api.annotation_queues.list_queues(page=page, limit=limit)):
        if getattr(queue, "name", None) == name:
            return queue
    return None


def _verdict(lf, trace_id, queue_id):
    cursor = None
    while True:
        resp = lf.api.scores.get_many(
            trace_id=trace_id,
            name=SCORE_NAME,
            source="ANNOTATION",
            queue_id=queue_id,
            limit=100,
            cursor=cursor,
        )
        for score in getattr(resp, "data", None) or []:
            value = getattr(score, "value", None)
            if isinstance(value, str) and value:
                return value
        cursor = getattr(getattr(resp, "meta", None), "cursor", None)
        if not cursor:
            return None


def _ensure_dataset(lf, name):
    from langfuse.api import NotFoundError
    try:
        lf.api.datasets.get(name)
    except NotFoundError:
        lf.create_dataset(name=name)


class Command(BaseCommand):
    help = "Upsert human-reviewed traces into a Langfuse dataset (no expected_output)"

    def add_arguments(self, parser):
        parser.add_argument("--queue", default=DEFAULT_QUEUE, help="Annotation queue name")
        parser.add_argument("--dataset", default=DEFAULT_DATASET, help="Langfuse dataset name")

    def handle(self, *args, **options):
        if not langfuse_tracing.configured():
            self.stdout.write("langfuse not configured; skipped")
            return
        lf = langfuse_tracing.client()
        queue = _queue(lf, options["queue"])
        if queue is None:
            self.stdout.write(f"queue {options['queue']} not found")
            return
        _ensure_dataset(lf, options["dataset"])
        synced = 0
        for item in langfuse_tracing.paged(
            lambda page, limit: lf.api.annotation_queues.list_queue_items(queue.id, page=page, limit=limit)
        ):
            if getattr(item, "object_type", None) != "TRACE":
                continue
            trace_id = getattr(item, "object_id", None)
            if not isinstance(trace_id, str) or not trace_id:
                continue
            verdict = _verdict(lf, trace_id, queue.id)
            if not verdict:
                continue
            row = AnswerFeedback.objects.filter(metadata__trace_id=trace_id).order_by("-id").first()
            if row is None:
                continue
            meta = row.metadata if isinstance(row.metadata, dict) else {}
            lf.create_dataset_item(
                dataset_name=options["dataset"],
                id=f"reviewed-{options['dataset']}-{trace_id}",
                input=row.question,
                metadata={
                    "verdict": verdict,
                    "reason": row.reason,
                    "trace_id": trace_id,
                    "version": meta.get("version") or "",
                },
                source_trace_id=trace_id,
            )
            synced += 1
        self.stdout.write(f"synced {synced} reviewed items to {options['dataset']}")
