"""Optional Langfuse self-host tracing/scoring. Missing keys = no-op; send failures never raise."""
import logging
import os

log = logging.getLogger(__name__)


def configured():
    return bool(
        os.environ.get("LANGFUSE_PUBLIC_KEY")
        and os.environ.get("LANGFUSE_SECRET_KEY")
        and os.environ.get("LANGFUSE_HOST")
    )


def callback_config():
    """Return (handler|None, langchain config fragment). Empty when disabled or setup fails."""
    if not configured():
        return None, {}
    try:
        from langfuse.langchain import CallbackHandler
        handler = CallbackHandler()
        return handler, {"callbacks": [handler]}
    except Exception:
        log.exception("langfuse callback setup failed")
        return None, {}


def client():
    from langfuse import get_client
    return get_client()


def score_id(session_id, answer_id):
    return f"feedback-{session_id}-{answer_id}"


def record_jev(handler, decision):
    """Attach JEV allow/capabilities onto the trace as an event (best-effort)."""
    if handler is None or not decision or not configured():
        return
    trace_id = getattr(handler, "last_trace_id", None)
    if not isinstance(trace_id, str) or not trace_id:
        return
    try:
        client().create_event(
            name="jev_decision",
            trace_context={"trace_id": trace_id},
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
