"""Export down-voted answer feedback as evaluation candidates (needs-review JSONL). Never auto-promotes."""
import json

from django.core.management.base import BaseCommand

from llm.models import AnswerFeedback


class Command(BaseCommand):
    help = "Write 👎 feedback rows to JSONL as needs-review evaluation candidates"

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True, help="Destination JSONL path")

    def handle(self, *args, **options):
        path = options["output"]
        count = 0
        with open(path, "w", encoding="utf-8") as out:
            for row in AnswerFeedback.objects.filter(rating="down").order_by("id"):
                meta = row.metadata if isinstance(row.metadata, dict) else {}
                record = {
                    "status": "needs-review",
                    "rating": row.rating,
                    "question": row.question,
                    "answer": row.answer,
                    "reason": row.reason,
                    "comment": row.comment,
                    "trace_id": meta.get("trace_id") or "",
                    "version": meta.get("version") or "",
                    "created_at": row.created_at.isoformat(),
                    "updated_at": row.updated_at.isoformat(),
                    "session_id": str(row.session_id),
                    "answer_id": row.answer_id,
                }
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
                count += 1
        self.stdout.write(f"wrote {count} candidates to {path}")
