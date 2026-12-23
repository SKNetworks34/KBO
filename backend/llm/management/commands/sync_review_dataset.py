"""Copy human-reviewed annotation-queue traces into a Langfuse dataset. Never writes expected_output.

Questions are masked (llm.service.llmops_pii) before saving, and nothing is written without --pii-confirmed.
Items the PII model did not answer for are skipped, so a saved masked item is never overwritten with names in it."""
from django.core.management.base import BaseCommand, CommandError

from llm.models import AnswerFeedback
from llm.service import langfuse_tracing, llmops_eval, llmops_pii

DEFAULT_DATASET = "kbo-feedback-reviewed"


class Command(BaseCommand):
    help = "Upsert human-reviewed traces into a Langfuse dataset (no expected_output)"

    def add_arguments(self, parser):
        parser.add_argument("--queue", default=llmops_eval.DEFAULT_QUEUE, help="Annotation queue name")
        parser.add_argument("--dataset", default=DEFAULT_DATASET, help="Langfuse dataset name")
        parser.add_argument("--pii-confirmed", action="store_true", help="개인정보가 남아 있지 않은지 확인했어요")

    def handle(self, *args, **options):
        try:
            llmops_eval.check_dataset_name(options["dataset"])
        except llmops_eval.LlmopsEvalError as exc:
            raise CommandError(str(exc)) from exc
        if not langfuse_tracing.configured():
            self.stdout.write("langfuse not configured; skipped")
            return
        if not options["pii_confirmed"]:
            raise CommandError("개인정보를 확인한 뒤 --pii-confirmed 를 붙여 주세요.")
        lf = langfuse_tracing.client()
        queue = llmops_eval.find_queue(lf, options["queue"])
        if queue is None:
            self.stdout.write(f"queue {options['queue']} not found")
            return
        names = llmops_pii.public_names()
        synced = skipped = 0
        for trace_id in sorted(llmops_eval.queued_trace_ids(lf, queue.id)):
            if not AnswerFeedback.objects.filter(metadata__trace_id=trace_id).exists():
                continue
            try:
                added = llmops_eval.add_dataset_item(None, options["dataset"], trace_id, queue=queue,
                                                     pii_confirmed=True, names=names)["added"]
            except llmops_eval.LlmopsEvalError as exc:
                if exc.status != 400:  # 400: no review verdict yet
                    raise
                continue
            synced += added
            skipped += not added
        self.stdout.write(f"synced {synced} reviewed items to {options['dataset']}")
        if skipped:
            self.stderr.write(f"개인정보 분류 모델(LLMOPS_PII_URL) 응답이 없어 저장하지 않고 건너뛴 대화 {skipped}개")
