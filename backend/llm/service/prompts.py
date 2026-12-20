"""Langfuse prompt registry. Missing keys or fetch errors keep the code fallback."""
import logging
import os
import threading
import time
from contextvars import ContextVar

from llm.service import langfuse_tracing

log = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 60
_current = ContextVar("langfuse_prompt_client", default=None)
prompt_label = ContextVar("llmops_prompt_label", default="production")
_fail_lock = threading.Lock()
_fail_until = {}


class _QuietFallback(logging.Filter):
    """The SDK dumps the whole failed response per missing prompt; get_prompt logs one line instead."""

    def filter(self, record):
        return not record.getMessage().startswith(("Returning fallback prompt", "Error while fetching prompt"))


logging.getLogger("langfuse").addFilter(_QuietFallback())

# name -> template variable names that the old .format/.replace path filled
TEMPLATE_VARS = {
    "kbo/club": ("today",),
    "kbo/nearby": ("kinds", "kind_label"),
}


def current_client():
    return _current.get()


def to_langfuse_template(text, var_names):
    for name in var_names:
        text = text.replace("{" + name + "}", "{{" + name + "}}")
    return text


def render_fallback(fallback, var_names, values):
    text = fallback
    for name in var_names:
        text = text.replace("{" + name + "}", str(values[name]))
    return text


def _failed_recently(name):
    now = time.monotonic()
    with _fail_lock:
        until = _fail_until.get(name)
        if until is None:
            return False
        if now < until:
            return True
        del _fail_until[name]
        return False


def _remember_failure(name):
    with _fail_lock:
        _fail_until[name] = time.monotonic() + CACHE_TTL_SECONDS


def _forget_failure(name):
    with _fail_lock:
        _fail_until.pop(name, None)


def get_prompt(name, fallback, **vars):
    """Return the prompt text. Unconfigured or fetch errors keep fallback rendering."""
    var_names = TEMPLATE_VARS.get(name, tuple(vars))
    rendered = render_fallback(fallback, var_names, vars) if vars else fallback
    _current.set(None)
    if not langfuse_tracing.configured():
        return rendered
    label = prompt_label.get()
    key = f"{name}@{label}"
    if _failed_recently(key):
        return rendered
    try:
        lf_fallback = to_langfuse_template(fallback, var_names)
        client = langfuse_tracing.client().get_prompt(
            name, label=label, fallback=lf_fallback, cache_ttl_seconds=CACHE_TTL_SECONDS,
            max_retries=0, fetch_timeout_seconds=1,
        )
        text = client.compile(**vars) if vars else client.compile()
        if getattr(client, "is_fallback", False):
            _remember_failure(key)
            log.warning("langfuse prompt %s not found or unreachable; using code fallback", key)
        else:
            _forget_failure(key)
            _current.set(client)
        return text
    except Exception:
        _remember_failure(key)
        log.exception("langfuse get_prompt failed; using fallback")
        return rendered


def call_kwargs(**extra):
    """progress.config_kwargs plus langfuse_prompt metadata when a live prompt client exists."""
    from llm.v2.progress import config_kwargs
    base = config_kwargs(**extra)
    prompt = current_client()
    if prompt is None:
        return base
    config = dict(base.get("config") or {})
    metadata = dict(config.get("metadata") or {})
    metadata["langfuse_prompt"] = prompt
    config["metadata"] = metadata
    return {"config": config}


def catalog():
    """(name, fallback) pairs uploaded by sync_prompts. Fallbacks stay the original constants."""
    from llm.v2.agent.baseball_sub_agent import BASEBALL_RULES
    from llm.v2.agent.chain import MAIN_RULES
    from llm.v2.agent.common import SPECIALIST_RULE_SUFFIX
    from llm.v2.agent.highlight_sub_agent import HIGHLIGHT_RULES
    from llm.v2.agent.place_sub_agent import PLACE_DATA_RULES
    from llm.v2.agent.travel_sub_agent import TRAVEL_RESEARCH_RULES
    from llm.v2.agent.web_sub_agent import RULES as WEB_RULES
    from llm.v2.club.agent import COMMUNITY_SYSTEM
    from llm.v2.club.prompts import SYSTEM as CLUB_SYSTEM
    from llm.v2.course.agent import PUBLIC_COURSE_SYSTEM
    from llm.v2.course.creation import RULES as CREATION_SYSTEM
    from llm.v2.course.editing import CANDIDATE_CHOICE_SYSTEM, EDIT_RULES
    from llm.v2.course.evidence_memory import REQUIREMENTS_SYSTEM
    from llm.v2.course.grounding import GROUNDING_SYSTEM
    from llm.v2.course.profile_features import PROFILE_SYSTEM
    from llm.v2.course.prompts import SYSTEM as COURSE_SYSTEM
    from llm.v2.course.quality_research import INTERIOR_SYSTEM
    from llm.v2.middleware.attachment_context import ATTACHMENT_EVIDENCE_RULES
    from llm.v2.middleware.jev_guidelines import CONTENT_RULES, GROUNDING_RULES, PERSONA, TONE_RULES
    from llm.v2.nearby.lodging import PAGE_CHECK_SYSTEM, REQUIREMENTS_SYSTEM as LODGING_REQUIREMENTS
    from llm.v2.nearby.prompts import SYSTEM as NEARBY_SYSTEM
    from llm.v2.venue.prompts import SYSTEM as VENUE_SYSTEM

    suffix = SPECIALIST_RULE_SUFFIX
    return (
        ("kbo/persona", PERSONA),
        ("kbo/content-rules", CONTENT_RULES),
        ("kbo/grounding-rules", GROUNDING_RULES),
        ("kbo/tone-rules", TONE_RULES),
        ("kbo/attachment-evidence", ATTACHMENT_EVIDENCE_RULES),
        ("kbo/main", MAIN_RULES),
        ("kbo/baseball", BASEBALL_RULES + suffix),
        ("kbo/travel", TRAVEL_RESEARCH_RULES + suffix),
        ("kbo/place", PLACE_DATA_RULES + suffix),
        ("kbo/web", WEB_RULES + suffix),
        ("kbo/highlight", HIGHLIGHT_RULES + suffix),
        ("kbo/club", CLUB_SYSTEM),
        ("kbo/club-community", COMMUNITY_SYSTEM),
        ("kbo/venue", VENUE_SYSTEM),
        ("kbo/nearby", NEARBY_SYSTEM),
        ("kbo/course", COURSE_SYSTEM),
        ("kbo/course-public", PUBLIC_COURSE_SYSTEM),
        ("kbo/course-creation", CREATION_SYSTEM),
        ("kbo/course-editing", EDIT_RULES),
        ("kbo/course-edit-choice", CANDIDATE_CHOICE_SYSTEM),
        ("kbo/course-grounding", GROUNDING_SYSTEM),
        ("kbo/course-quality-research", INTERIOR_SYSTEM),
        ("kbo/course-evidence-memory", REQUIREMENTS_SYSTEM),
        ("kbo/course-profile-features", PROFILE_SYSTEM),
        ("kbo/lodging-requirements", LODGING_REQUIREMENTS),
        ("kbo/lodging-pages", PAGE_CHECK_SYSTEM),
    )


def stored_text(name, fallback):
    return to_langfuse_template(fallback, TEMPLATE_VARS.get(name, ()))
