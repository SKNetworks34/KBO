from django.core.management.base import BaseCommand, CommandError

from llm.service.llmops_eval import LlmopsEvalError, run_judge


class Command(BaseCommand):
    help = "Sample recent traces and write judge_* scores (off unless LLMOPS_JUDGE_ENABLED)"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20)

    def handle(self, *args, **options):
        try:
            result = run_judge(limit=options["limit"])
        except LlmopsEvalError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"judged {result.get('scored', 0)} agreement {result.get('agreement')}")
