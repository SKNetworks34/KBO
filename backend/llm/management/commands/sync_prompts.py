"""Upload code fallback prompts to Langfuse. Same text does not create a new version."""
from urllib.parse import quote

from django.core.management.base import BaseCommand, CommandError

from llm.service import langfuse_tracing
from llm.service import prompts


def _encoded(name):
    # api.prompts.get does not encode; Langfuse.get_prompt does. Encode once here.
    return quote(name, safe="")


def _meta(lf, name):
    rows = list(getattr(lf.api.prompts.list(name=name, limit=50), "data", None) or [])
    return next((row for row in rows if getattr(row, "name", None) == name), None)


def _latest(lf, name, meta):
    version = max(meta.versions)
    return lf.api.prompts.get(_encoded(name), version=version, resolve=False)


def _has_label(meta, label):
    return label in (getattr(meta, "labels", None) or [])


def plan_one(lf, name, text, label):
    """Return action: create, skip, or version. Does not write."""
    meta = _meta(lf, name)
    if meta is None:
        return "create", [label]
    latest = _latest(lf, name, meta)
    if getattr(latest, "prompt", None) == text:
        return "skip", []
    labels = [label] if label != "production" or not _has_label(meta, "production") else []
    return "version", labels


def apply_one(lf, name, text, action, labels):
    if action == "skip":
        return
    lf.create_prompt(name=name, prompt=text, labels=labels, type="text")


class Command(BaseCommand):
    help = "코드 fallback 프롬프트를 Langfuse에 올린다. 내용이 같으면 새 버전을 만들지 않는다."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--label", default="production")

    def handle(self, *args, **options):
        if not langfuse_tracing.configured():
            raise CommandError("LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST가 필요합니다.")
        lf = langfuse_tracing.client()
        dry = options["dry_run"]
        label = options["label"]
        for name, fallback in prompts.catalog():
            text = prompts.stored_text(name, fallback)
            action, labels = plan_one(lf, name, text, label)
            if action == "skip":
                continue
            self.stdout.write(name)
            if not dry:
                apply_one(lf, name, text, action, labels)
