"""Optional Langfuse self-host tracing/scoring. Missing keys = no-op; send failures never raise."""
import hashlib
import hmac
import json
import logging
import os
import re

log = logging.getLogger(__name__)

# Langfuse 5.3.0 MaskFunction: mask(*, data, **kwargs) -> JSON-serializable data.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 뒷자리 5~8 은 외국인등록번호. 하이픈 없이 적은 것은 소수점 아래 숫자(0.900101…)를 빼고 잡는다.
_RRN = re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?:-|(?<!\d\.\d{6}))[1-8]\d{6}(?!\d)")
_PHONE = re.compile(
    r"(?<!\d)(?:\+82[-\s]?|0)1[016789][-\s]?\d{3,4}[-\s]?\d{4}(?!\d)"
    r"|(?<!\d)0\d{1,2}[-\s]\d{3,4}[-\s]\d{4}(?!\d)"
    # 점으로 나눈 번호는 실제 국번만: 날짜(2026.12.23)·버전(1.010.1234.5678)·IP 는 잡지 않는다.
    r"|(?<!\d)(?<!\d\.)(?:\+82[-.\s]?|0)(?:2|1[016789]|[3-8]\d)\.\d{3,4}\.\d{4}(?!\.?\d)"
)


def mask_pii(*, data, **kwargs):
    return _mask_value(data)


def _mask_value(value):
    if isinstance(value, str):
        value = _EMAIL.sub("[EMAIL]", value)
        value = _RRN.sub("[RRN]", value)
        return _PHONE.sub("[PHONE]", value)
    if isinstance(value, dict):
        return {key: _mask_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_mask_value(item) for item in value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    # Unknown object (LangChain messages, pydantic...): let Langfuse's own serializer make it JSON-safe, then mask.
    try:
        from langfuse._utils.serializer import EventSerializer
        plain = json.loads(json.dumps(value, cls=EventSerializer))
    except Exception:
        return "[UNSERIALIZABLE]"
    return _mask_value(plain) if isinstance(plain, (str, dict, list)) else plain


_mask_installed = False


def _ensure_mask():
    global _mask_installed
    if _mask_installed or not configured():
        return
    from langfuse import Langfuse
    Langfuse(mask=mask_pii)
    _mask_installed = True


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


PREVIEW_CHARS = 2000


def _link_prompt(handler, run_id, metadata):
    """SDK 5.3.0 registers langfuse_prompt only on a parent chain. Attach it on the generation too."""
    prompt = (metadata or {}).get("langfuse_prompt")
    if prompt is None:
        from llm.service.prompts import current_client
        prompt = current_client()
    generation = handler._runs.get(run_id) if prompt is not None else None
    if generation is not None and hasattr(generation, "update"):
        try:
            generation.update(prompt=prompt)
        except Exception:
            log.exception("langfuse prompt link failed")


def callback_config(session=None):
    """Return (handler|None, langchain config fragment). Empty when disabled or setup fails.

    Langfuse 5.3.0 CallbackHandler reads langchain metadata keys
    langfuse_session_id / langfuse_user_id / langfuse_tags.
    langfuse_prompt on the model invoke metadata is copied onto the generation.
    """
    if not configured():
        return None, {}
    try:
        from langfuse.langchain import CallbackHandler

        _ensure_mask()
        handler = CallbackHandler()

        def _attach(start):
            def wrapped(*args, **kwargs):
                start(*args, **kwargs)
                _link_prompt(handler, kwargs.get("run_id"), kwargs.get("metadata"))
            return wrapped

        handler.on_chat_model_start = _attach(handler.on_chat_model_start)
        handler.on_llm_start = _attach(handler.on_llm_start)
        metadata = {"langfuse_tags": ["chain:v2"]}
        if session is not None:
            metadata["langfuse_session_id"] = str(session.id)
            user_id = hashed_user_id(session)
            if user_id:
                metadata["langfuse_user_id"] = user_id
        return handler, {"callbacks": [handler], "metadata": metadata}
    except Exception:
        log.exception("langfuse callback setup failed")
        return None, {}


def preview_hits(rows, *, id_keys=("doc_id", "scene_id", "id"), score_keys=("dist", "score", "rrf")):
    """Keep document id, score, and a short prefix. Cap the serialized preview."""
    import json
    hits = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        doc_id = next((row.get(k) or meta.get(k) for k in id_keys if row.get(k) or meta.get(k)), None)
        score = next((row.get(k) if row.get(k) is not None else meta.get(k)
                      for k in score_keys if row.get(k) is not None or meta.get(k) is not None), None)
        body = row.get("content") or row.get("description") or row.get("text") or ""
        hits.append({"id": doc_id, "score": score, "preview": str(body)[:200]})
    text = json.dumps(hits, ensure_ascii=False, default=str)
    while hits and len(text) > PREVIEW_CHARS:
        last = hits[-1]
        preview = last.get("preview") or ""
        overflow = len(text) - PREVIEW_CHARS
        if len(preview) > overflow:
            last["preview"] = preview[: len(preview) - overflow]
        elif preview:
            last["preview"] = ""
        else:
            hits.pop()
        text = json.dumps(hits, ensure_ascii=False, default=str)
    return text if len(text) <= PREVIEW_CHARS else "[]"


def preview_highlight(result):
    """Highlight tool JSON: scene id, score, description prefix."""
    import json
    if isinstance(result, tuple):
        result = result[0]
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            return str(result)[:PREVIEW_CHARS]
    items = result.get("items") if isinstance(result, dict) else result
    rows = []
    for item in items or []:
        if isinstance(item, dict):
            rows.append({
                "scene_id": item.get("scene_id"),
                "score": item.get("score"),
                "description": item.get("description") or "",
            })
        elif isinstance(item, (list, tuple)) and item:
            rows.append({"scene_id": item[0], "score": item[1] if len(item) > 1 else None})
    return preview_hits(rows, id_keys=("scene_id", "id"), score_keys=("score",))


def trace_search(name, query, run, summarize):
    """Record a retriever span. Missing keys run the search unchanged."""
    if not configured():
        return run()
    try:
        cm = client().start_as_current_observation(
            name=name, as_type="retriever",
            input={"query": str(query)[:PREVIEW_CHARS]},
        )
    except Exception:
        log.exception("langfuse search span setup failed")
        return run()
    with cm as obs:
        result = run()
        try:
            obs.update(output=summarize(result))
        except Exception:
            log.exception("langfuse search span update failed")
        return result


def client():
    _ensure_mask()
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
