"""Optional Langfuse self-host tracing/scoring. Missing keys = no-op; send failures never raise."""
import hashlib
import hmac
import logging
import os

log = logging.getLogger(__name__)


def configured():
    return bool(
        os.environ.get("LANGFUSE_PUBLIC_KEY")
        and os.environ.get("LANGFUSE_SECRET_KEY")
        and os.environ.get("LANGFUSE_HOST")
    )


def hashed_user_id(session):
    """Stable Langfuse user_id. Never returns raw member/guest ids or emails."""
    if session is None:
        return None
    if getattr(session, "user_id", None):
        kind, raw = "member", session.user_id
    elif getattr(session, "guest", None):
        kind, raw = "guest", session.guest
    else:
        return None
    from django.conf import settings
    digest = hmac.new(
        str(settings.SECRET_KEY).encode("utf-8"),
        str(raw).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:16]
    return f"{kind}:{digest}"


def callback_config(session=None):
    """Return (handler|None, langchain config fragment). Empty when disabled or setup fails.

    Langfuse 5.3.0 CallbackHandler reads langchain metadata keys
    langfuse_session_id / langfuse_user_id / langfuse_tags.
    """
    if not configured():
        return None, {}
    try:
        from langfuse.langchain import CallbackHandler
        handler = CallbackHandler()
        metadata = {"langfuse_tags": ["chain:v2"]}
        if session is not None:
            metadata["langfuse_session_id"] = str(session.id)
            user_id = hashed_user_id(session)
            if user_id:
                metadata["langfuse_user_id"] = user_id
        return handler, {"callbacks": [handler], "metadata": metadata, "tags": ["chain:v2"]}
    except Exception:
        log.exception("langfuse callback setup failed")
        return None, {}


def client():
    from langfuse import get_client
    return get_client()


def paged(fetch, limit=100):
    """Yield `.data` rows from page-based Langfuse list APIs."""
    page = 1
    while True:
        resp = fetch(page, limit)
        rows = list(getattr(resp, "data", None) or [])
        yield from rows
        total_pages = getattr(getattr(resp, "meta", None), "total_pages", 1) or 1
        if page >= total_pages or not rows:
            return
        page += 1


def score_id(session_id, answer_id):
    return f"feedback-{session_id}-{answer_id}"


def record_jev(handler, decision):
    """Attach JEV allow/capabilities onto the trace as an event (best-effort).

    Caller already gates handler/trace_id; missing keys no-op (create_event fails quietly).
    """
    if not decision:
        return
    try:
        client().create_event(
            name="jev_decision",
            trace_context={"trace_id": handler.last_trace_id},
            metadata={
                "allowed": decision.get("allowed"),
                "capabilities": decision.get("capabilities"),
                "course_request": decision.get("course_request"),
            },
        )
    except Exception:
        log.exception("langfuse jev event failed")


def sync_feedback_score(*, session_id, answer_id, trace_id, rating, reason="", comment=""):
    """Upsert user_feedback score (up=1/down=0) or delete when rating is None. Never raises."""
    if not configured():
        return
    sid = score_id(session_id, answer_id)
    try:
        lf = client()
        if rating is None:
            lf.flush()  # drain queued create_score so delete is not undone by a late flush
            lf.api.scores.delete(score_id=sid)
            return
        if not isinstance(trace_id, str) or not trace_id:
            return
        parts = [p for p in (reason or "", comment or "") if p]
        lf.create_score(
            name="user_feedback",
            value=1 if rating == "up" else 0,
            trace_id=trace_id,
            score_id=sid,
            comment=" | ".join(parts),
            data_type="NUMERIC",
        )
    except Exception:
        log.exception("langfuse feedback score sync failed")
