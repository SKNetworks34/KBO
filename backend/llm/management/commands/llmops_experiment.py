from django.core.management.base import BaseCommand, CommandError

from llm.service.llmops_eval import LlmopsEvalError, experiment_gate


class Command(BaseCommand):
    help = "Run dataset experiment and fail CI when score drops vs baseline"

    def add_arguments(self, parser):
        parser.add_argument("--dataset", required=True)
        parser.add_argument("--baseline", required=True)
        parser.add_argument("--fail-under", type=float, default=None)
        parser.add_argument("--prompt-label", default="production")

    def handle(self, *args, **options):
        try:
            summary, failed = experiment_gate(
                options["dataset"], options["baseline"], options["fail_under"], options["prompt_label"],
            )
        except LlmopsEvalError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"score {summary.get('score')} run {summary.get('run_name')}")
        if failed:
            raise SystemExit(1)
