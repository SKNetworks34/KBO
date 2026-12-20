"""Enqueue 👎 feedback traces into a Langfuse annotation queue. Human review happens in the Langfuse UI."""
from django.core.management.base import BaseCommand

from llm.models import AnswerFeedback
from llm.service import langfuse_tracing

DEFAULT_QUEUE = "feedback-review"
SCORE_CONFIG = "review_verdict"
CATEGORIES = (("correct", 1.0), ("incorrect", 0.0), ("unsafe", -1.0))


def _score_config_id(lf):
    for cfg in langfuse_tracing.paged(lambda page, limit: lf.api.score_configs.get(page=page, limit=limit)):
        if getattr(cfg, "name", None) == SCORE_CONFIG and not getattr(cfg, "is_archived", False):
            return cfg.id
    from langfuse.api.commons.types import ConfigCategory, ScoreConfigDataType
    created = lf.api.score_configs.create(
        name=SCORE_CONFIG,
        data_type=ScoreConfigDataType.CATEGORICAL,
        categories=[ConfigCategory(label=label, value=value) for label, value in CATEGORIES],
    )
    return created.id


def _queue(lf, name):
    for queue in langfuse_tracing.paged(lambda page, limit: lf.api.annotation_queues.list_queues(page=page, limit=limit)):
        if getattr(queue, "name", None) == name:
            return queue
    return lf.api.annotation_queues.create_queue(name=name, score_config_ids=[_score_config_id(lf)])


def _queued_trace_ids(lf, queue_id):
    return {
        item.object_id
        for item in langfuse_tracing.paged(
            lambda page, limit: lf.api.annotation_queues.list_queue_items(queue_id, page=page, limit=limit)
        )
        if str(getattr(item, "object_type", "TRACE")) in ("TRACE", "AnnotationQueueObjectType.TRACE")
    }


class Command(BaseCommand):
    help = "Add 👎 feedback traces with trace_id to a Langfuse annotation queue (idempotent)"

    def add_arguments(self, parser):
        parser.add_argument("--queue", default=DEFAULT_QUEUE, help="Annotation queue name")
        parser.add_argument("--dry-run", action="store_true", help="Print candidates without writing to Langfuse")

    def handle(self, *args, **options):
        traces = []
        seen = set()
        for row in AnswerFeedback.objects.filter(rating="down").order_by("id"):
            meta = row.metadata if isinstance(row.metadata, dict) else {}
            tid = meta.get("trace_id")
            if isinstance(tid, str) and tid and tid not in seen:
                seen.add(tid)
                traces.append(tid)
        if options["dry_run"]:
            self.stdout.write(f"dry-run: {len(traces)} traces would be queued to {options['queue']}")
            return
        if not langfuse_tracing.configured():
            self.stdout.write("langfuse not configured; skipped")
            return
        lf = langfuse_tracing.client()
        queue = _queue(lf, options["queue"])
        existing = _queued_trace_ids(lf, queue.id)
        added = 0
        for tid in traces:
            if tid in existing:
                continue
            lf.api.annotation_queues.create_queue_item(queue.id, object_id=tid, object_type="TRACE")
            added += 1
        self.stdout.write(f"queued {added} traces to {options['queue']}")
