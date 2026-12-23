"""run.py jev 결과 파일을 합쳐 LLMOps "질문 분류" 탭의 정답률로 저장한다. 측정일은 파일 수정 시각이다."""
import json
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from llm.service import llmops_agents


class Command(BaseCommand):
    help = "Store a merged summary of evaluation/run.py jev result files (no model calls)"

    def add_arguments(self, parser):
        parser.add_argument("--input", nargs="+", action="extend", required=True, type=Path)
        parser.add_argument("--force", action="store_true", help="저장된 것보다 문항이 적거나 오래된 결과로도 덮어써요")

    def handle(self, *args, **options):
        files = []
        for path in options["input"]:
            try:
                measured = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                files.append((measured, path.name, json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError) as exc:
                raise CommandError(f"{path}: 읽지 못했어요.") from exc
        try:
            summary = llmops_agents.save_scores(files, force=options["force"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        exact, total = summary["guard"]
        self.stdout.write(
            f"문항 {summary['count']}/{summary['total']}개를 저장했어요(실행 오류 {summary['errors']}개). 허용/거절 {exact}/{total}"
        )
