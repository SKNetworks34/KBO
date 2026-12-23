"""최근 대화의 질문·답변을 판정해 Langfuse score pii_status(없음/가림/확인 필요)를 남긴다. comment 는 종류별 개수만."""
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone

from django.core.management.base import BaseCommand, CommandError

from llm.service import langfuse_admin, langfuse_tracing, llmops_eval, llmops_pii

log = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Label recent conversations with the Langfuse score pii_status (counts only, never values)"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=1)
        parser.add_argument("--limit", type=int, default=50)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        days, limit, dry_run = options["days"], options["limit"], options["dry_run"]
        if days < 1 or limit < 1:
            raise CommandError("--days 와 --limit 은 1 이상이어야 합니다.")
        if not (langfuse_tracing.configured() and langfuse_admin.configured()):
            raise CommandError("Langfuse가 설정되지 않았습니다.")
        if not llmops_pii.model_ready():
            raise CommandError(
                "개인정보 분류 모델에 연결할 수 없어 아무것도 쓰지 않았어요. LLMOPS_PII_URL과 라벨러 서버를 확인해 주세요.")
        if llmops_pii.roster_empty():
            self.stdout.write(llmops_pii.ROSTER_EMPTY)
        end = datetime.now(timezone.utc)
        try:
            rows, truncated = langfuse_admin.observations(end - timedelta(days=days), end, fields=langfuse_admin.LIST_FIELDS)
            statuses, failed, unread, too_long = self._label(langfuse_admin.group_traces(rows)[:limit], dry_run)
        except langfuse_admin.LangfuseAdminError as exc:
            raise CommandError(str(exc)) from exc
        summary = ", ".join(f"{llmops_pii.STATUS_LABELS[key]} {statuses[key]}" for key in ("none", "masked", "check"))
        self.stdout.write(f"{'[dry-run] ' if dry_run else ''}{sum(statuses.values())}개 대화: {summary}")
        if failed:
            self.stdout.write(f"모델 응답이 없거나 저장이 거절돼 건너뛴 대화 {failed}개")
        if unread:
            self.stdout.write(f"대화를 읽지 못해 건너뛴 대화 {unread}개")
        if too_long:
            self.stdout.write(f"글이 라벨러 상한 {llmops_eval.MESSAGE_MAX:,}자를 넘어 건너뛴 대화 {too_long}개")
        if truncated:
            self.stdout.write("페이지 상한에 도달해 일부 대화만 봤어요.")
        langfuse_admin.audit(log, "llmops_pii", "label", None, labeled=sum(statuses.values()),
                             skipped=failed + unread + too_long, dry_run=dry_run)

    def _label(self, traces, dry_run):
        from langfuse.api.scores.types.create_score_request import CreateScoreRequest

        lf = None if dry_run else langfuse_tracing.client()
        names = llmops_pii.public_names()
        statuses, failed, unread, too_long = Counter(), 0, 0, 0
        for trace in traces:
            trace_id = trace["trace_id"]
            try:
                talk = langfuse_admin.conversation(trace_id)
            except langfuse_admin.LangfuseAdminError:  # 이 대화만 건너뛴다
                unread += 1
                continue
            texts = [text for text in (talk["question"], talk["answer"]) if text]
            if not texts:
                continue
            if any(len(text) > llmops_eval.MESSAGE_MAX for text in texts):
                too_long += 1
                continue
            results = llmops_pii.label_many(texts, names)
            if not all(result["model"] for result in results):
                failed += 1
                continue
            status = llmops_pii.worst(results)
            if not dry_run:
                found = llmops_pii.counts(results)
                response = lf.api.scores.create(request=[CreateScoreRequest(
                    id=f"pii-status-{trace_id}", trace_id=trace_id, name=langfuse_admin.PII_SCORE,
                    value=llmops_pii.STATUS_LABELS[status], data_type="CATEGORICAL", source="API",
                    comment=", ".join(f"{kind} {count}" for kind, count in sorted(found.items())) or None,
                )])
                if getattr(response, "rejected", 0):
                    failed += 1
                    continue
            statuses[status] += 1
        return statuses, failed, unread, too_long
