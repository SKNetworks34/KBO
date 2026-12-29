"""LLMOps 검수·데이터셋·실험·온라인 judge. 모델 호출은 기본 꺼짐."""
import hashlib
import hmac
import logging
import os
import random
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone as dj_tz

from llm.models import AnswerFeedback, LlmopsEvalConfig, LlmopsReviewLock
from llm.service import langfuse_admin, langfuse_tracing, llmops_budget, llmops_pii, prompts
from llm.service.llmops_prompts import RATES

log = logging.getLogger(__name__)
DEFAULT_QUEUE = "feedback-review"
SCORE_CONFIG = "review_verdict"
CATEGORIES = (("correct", 1.0), ("incorrect", 0.0), ("unsafe", -1.0))
LOCK_TTL = 600
VERDICTS = {label for label, _ in CATEGORIES}
RULES = ("thumbs_down", "jev_reject", "error", "slow")
# 규칙에 안 걸린 대화를 JEV 에 묻는 다섯 번째 규칙. 기본 꺼짐이고 sample_rate 는 JEV 가 고르지 않은 대화 중 확인할 비율이다.
JEV_PICK = "jev_pick"
JEV_PICK_LIMIT = 20  # 한 번 실행에서 묻는 수(LLMOPS_JEV_PICK_LIMIT)
JEV_PICK_BUDGET = 0.05  # 하루 USD(LLMOPS_JEV_PICK_DAILY_BUDGET)
JEV_PICK_COST = 0.002  # 호출 전 예약액. 질문·답이 MESSAGE_MAX 자씩이고 1자를 1토큰으로 잡아도 넘지 않는다
JEV_PICK_FAILURES = 3  # 연달아 이만큼 실패하면 그 실행을 멈춘다
JEV_PICK_STALE = 600  # 초. 중단된 실행이 남긴 "묻는 중" 표시는 이 뒤에 다시 묻는다
EXPERIMENT_COST_PER_ITEM = 0.05  # USD reserved per dataset item
JUDGE_COST = 0.01  # USD reserved per judged turn
# 사람이 고른 대화만 담는 데이터셋. 기존 59문항 파일과 섞지 않는다.
USER_DATASETS = {"classifier": "kbo-user-classifier", "answer": "kbo-user-answer"}
SPLITS = ("train", "test")
COURSE_REQUESTS = ("NONE", "NEW", "EDIT")
QUESTION_MAX = 4000
MESSAGE_MAX = 20000  # 라벨러는 이보다 긴 글을 받지 않는다
REQUIRED_MAX = 20
DEFAULT_RULES = {**{name: {"enabled": True, "sample_rate": 1.0} for name in RULES},
                 JEV_PICK: {"enabled": False, "sample_rate": 0.1}}


class LlmopsEvalError(langfuse_admin.LangfuseAdminError):
    pass


def reviewer_hash(user):
    digest = hmac.new(str(settings.SECRET_KEY).encode(), str(user.pk).encode(), hashlib.sha256).hexdigest()
    return digest[:16]


def _audit(action, user, **extra):
    langfuse_admin.audit(log, "llmops_eval", action, user, **extra)


def _lf():
    if not langfuse_tracing.configured() or not langfuse_admin.configured():
        raise LlmopsEvalError("Langfuse가 설정되지 않았습니다.", 503)
    return langfuse_tracing.client()


def _score_config_id(lf):
    for cfg in langfuse_tracing.paged(lambda page, limit: lf.api.score_configs.get(page=page, limit=limit)):
        if getattr(cfg, "name", None) == SCORE_CONFIG and not getattr(cfg, "is_archived", False):
            return cfg.id
    from langfuse.api.commons.types import ConfigCategory, ScoreConfigDataType
    created = lf.api.score_configs.create(
        name=SCORE_CONFIG,
        data_type=ScoreConfigDataType.CATEGORICAL,
        categories=[ConfigCategory(label=label, value=value) for label, value in CATEGORIES],
    )
    return created.id


def find_queue(lf, name):
    for queue in langfuse_tracing.paged(lambda page, limit: lf.api.annotation_queues.list_queues(page=page, limit=limit)):
        if getattr(queue, "name", None) == name:
            return queue
    return None


def _queue(lf, name):
    return find_queue(lf, name) or lf.api.annotation_queues.create_queue(name=name, score_config_ids=[_score_config_id(lf)])


def queued_trace_ids(lf, queue_id):
    return {
        item.object_id
        for item in langfuse_tracing.paged(
            lambda page, limit: lf.api.annotation_queues.list_queue_items(queue_id, page=page, limit=limit)
        )
        if getattr(item, "object_type", "TRACE") == "TRACE"
    }


def enqueue(lf, queue, trace_ids):
    """Add traces missing from the queue; returns how many were added."""
    existing = queued_trace_ids(lf, queue.id)
    added = 0
    for tid in trace_ids:
        if tid in existing:
            continue
        lf.api.annotation_queues.create_queue_item(queue.id, object_id=tid, object_type="TRACE")
        existing.add(tid)
        added += 1
    return added


def _cfg(key, default):
    row, _ = LlmopsEvalConfig.objects.get_or_create(key=key, defaults={"value": default})
    return row


def rules():
    row = LlmopsEvalConfig.objects.filter(key="auto_queue").first()
    stored = row.value if row else DEFAULT_RULES
    out = {}
    for name, default in DEFAULT_RULES.items():
        item = stored.get(name) if isinstance(stored, dict) else None
        item = item if isinstance(item, dict) else default
        rate = item.get("sample_rate", default["sample_rate"])
        try:
            rate = min(1.0, max(0.0, float(rate)))
        except (TypeError, ValueError):
            rate = default["sample_rate"]
        out[name] = {"enabled": bool(item.get("enabled", default["enabled"])), "sample_rate": rate}
    return out


def save_rules(payload, user):
    if not isinstance(payload, dict):
        raise LlmopsEvalError("규칙 형식이 올바르지 않습니다.", 400)
    current = rules()
    for name in DEFAULT_RULES:
        item = payload.get(name)
        if item is None:
            continue
        if not isinstance(item, dict):
            raise LlmopsEvalError("규칙 형식이 올바르지 않습니다.", 400)
        if "enabled" in item:
            current[name]["enabled"] = bool(item["enabled"])
        if "sample_rate" in item:
            try:
                rate = float(item["sample_rate"])
            except (TypeError, ValueError) as exc:
                raise LlmopsEvalError("샘플 비율이 올바르지 않습니다.", 400) from exc
            if rate < 0 or rate > 1:
                raise LlmopsEvalError("샘플 비율은 0과 1 사이여야 합니다.", 400)
            current[name]["sample_rate"] = rate
    row = _cfg("auto_queue", DEFAULT_RULES)
    row.value = current
    row.save(update_fields=["value", "updated_at"])
    _audit("rules", user, rules=current)
    return current


def _sampled(trace_id, rate):
    if rate >= 1:
        return True
    if rate <= 0:
        return False
    bucket = int(hashlib.sha256(trace_id.encode()).hexdigest(), 16) % 10000
    return bucket < int(rate * 10000)


def _window(days=7):
    end = datetime.now(timezone.utc)
    return end - timedelta(days=days), end


def queue_trace(trace_id, user=None, queue_name=DEFAULT_QUEUE):
    if not langfuse_admin.TRACE_ID.match(trace_id or ""):
        raise LlmopsEvalError("trace_id가 올바르지 않습니다.", 400)
    lf = _lf()
    queue = _queue(lf, queue_name)
    added = bool(enqueue(lf, queue, [trace_id]))
    if user is not None:
        _audit("queue_item", user, trace_id=trace_id, added=added)
    return {"queued": True, "added": added, "trace_id": trace_id, "queue_id": queue.id}


def auto_queue(dry_run=False, queue_name=DEFAULT_QUEUE):
    start, end = _window()
    obs, truncated = langfuse_admin.observations(start, end, fields=langfuse_admin.LIST_FIELDS)
    score_rows, score_trunc = langfuse_admin.scores(start, end)
    traces = langfuse_admin.group_traces(obs, langfuse_admin._feedback_map(score_rows))
    latencies = [t["latency_ms"] for t in traces if t.get("latency_ms") is not None]
    p95 = langfuse_admin._percentile(latencies, 95)
    cfg = rules()
    wanted = {name: [] for name in RULES}
    matched = set()  # 규칙에 걸린 대화(샘플에서 빠진 것 포함)는 jev_pick 이 묻지 않는다
    for trace in traces:
        tid = trace["trace_id"]
        hits = []
        if cfg["thumbs_down"]["enabled"] and trace.get("feedback") == "down":
            hits.append("thumbs_down")
        if cfg["jev_reject"]["enabled"] and trace.get("jev_allowed") is False:
            hits.append("jev_reject")
        if cfg["error"]["enabled"] and trace.get("error"):
            hits.append("error")
        if cfg["slow"]["enabled"] and p95 is not None and (trace.get("latency_ms") or 0) > p95:
            hits.append("slow")
        if hits:
            matched.add(tid)
        for name in hits:
            if _sampled(tid + ":" + name, cfg[name]["sample_rate"]):
                wanted[name].append(tid)
    ids = list(dict.fromkeys(tid for name in RULES for tid in wanted[name]))
    result = {
        "dry_run": dry_run, "p95_ms": p95, "candidates": {k: len(v) for k, v in wanted.items()},
        "unique": len(ids), "added": 0, "truncated": truncated or score_trunc, "rules": cfg,
    }
    if dry_run:
        return result
    lf = _lf()
    queue = _queue(lf, queue_name)
    result["added"] = enqueue(lf, queue, ids)
    if cfg[JEV_PICK]["enabled"]:
        # 답이 끝나기 전의 turn 에는 최상위 LangGraph 단계가 아직 없다.
        finished = {row.get("traceId") for row in obs
                    if row.get("name") == "LangGraph" and not row.get("parentObservationId")}
        rest = [t["trace_id"] for t in traces if t["trace_id"] in finished and t["trace_id"] not in matched]
        result[JEV_PICK] = _jev_pick(lf, queue, rest, cfg[JEV_PICK]["sample_rate"])
    return result


def _pick_key(trace_id):
    return f"{JEV_PICK}:{hashlib.sha256(trace_id.encode()).hexdigest()}"  # key 는 80자까지


def _claim(trace_id):
    """"묻는 중" 표시를 만든다. 이미 있으면(다른 실행이 잡았거나 물어봤으면) None."""
    try:
        with transaction.atomic():
            return LlmopsEvalConfig.objects.create(key=_pick_key(trace_id), value={"trace_id": trace_id, "asking": True})
    except IntegrityError:
        return None


def _finish(row, trace_id):
    """"묻는 중" 표시를 끝난 표시로 바꾼다. 글은 담지 않는다."""
    row.value = {"trace_id": trace_id}
    row.save(update_fields=["value", "updated_at"])


def _save_pick(lf, trace_id, reasons, check):
    """pii_status 처럼 trace 의 score 로 남긴다. 값은 picked/check/none, comment 는 고른 기준 이름뿐."""
    from langfuse.api.scores.types.create_score_request import CreateScoreRequest
    response = lf.api.scores.create(request=[CreateScoreRequest(
        id=f"jev-pick-{trace_id}", trace_id=trace_id, name=JEV_PICK,
        value="picked" if reasons else "check" if check else "none", data_type="CATEGORICAL",
        comment=",".join(reasons) or None, source="API",
    )])
    if getattr(response, "rejected", 0):
        raise LlmopsEvalError("Langfuse가 선별 이유를 거절해 저장하지 못했어요.", 502)


def _jev_pick(lf, queue, trace_ids, check_rate):
    """JEV 가 하나라도 예라 한 대화를 큐에 넣는다.

    물어본 표시(DB, 겹친 실행과 score 조회 지연에도 두 번 묻지 않게)는 답을 저장했거나 보낼 것이 없는(질문 없음·개인정보 확인 필요)
    대화에만 남는다."""
    from llm.service import llmops_jev_pick
    from llm.v2.middleware import jev_guidelines

    out = {"asked": 0, "picked": 0, "checked": 0, "pii_skipped": 0, "errors": 0, "stopped": None}
    limit = langfuse_admin.env_float("LLMOPS_JEV_PICK_LIMIT", JEV_PICK_LIMIT)
    budget = langfuse_admin.env_float("LLMOPS_JEV_PICK_DAILY_BUDGET", JEV_PICK_BUDGET)
    if not llmops_pii.model_ready():
        return {**out, "stopped": "pii"}
    try:
        client = jev_guidelines._client()
    except (KeyError, ValueError):  # OPENROUTER_API_KEY 없음 또는 빈 값
        return {**out, "stopped": "no_key"}
    stale = dj_tz.now() - timedelta(seconds=JEV_PICK_STALE)
    LlmopsEvalConfig.objects.filter(key__startswith=f"{JEV_PICK}:", value__asking=True, updated_at__lt=stale).delete()
    queued = queued_trace_ids(lf, queue.id)
    known = set(LlmopsEvalConfig.objects.filter(key__in=[_pick_key(t) for t in trace_ids]).values_list("key", flat=True))
    names = llmops_pii.public_names()
    failures = 0
    for tid in trace_ids:
        if tid in queued or _pick_key(tid) in known:
            continue
        if failures >= JEV_PICK_FAILURES:
            out["stopped"] = "errors"
            break
        if out["asked"] >= limit:
            out["stopped"] = "limit"
            break
        row = _claim(tid)
        if row is None:
            continue
        keep = False  # 물어본 표시를 남길지
        try:
            talk = langfuse_admin.conversation(tid)
            if not talk["question"]:  # 물을 것이 없다. 표시를 남겨 다시 조회하지 않는다
                _finish(row, tid)
                keep = True
                continue
            shown = llmops_pii.label_many([_cut(talk["question"]), _cut(talk["answer"] or "")], names)
            if not all(part["model"] for part in shown):
                out["pii_skipped"] += 1
                failures += 1
                continue
            if any(part["status"] == "check" for part in shown):  # 확인 필요: 가리지 못한 정보가 남을 수 있다
                out["pii_skipped"] += 1
                _finish(row, tid)
                keep = True
                continue
            try:
                token = llmops_budget.reserve(JEV_PICK, JEV_PICK_COST, budget)
            except llmops_budget.BudgetExceeded:
                out["stopped"] = "budget"
                break
            cost = JEV_PICK_COST  # 실패하거나 사용량이 없으면 예약액을 쓴 것으로 센다
            out["asked"] += 1
            try:
                reply = llmops_jev_pick.ask(client, shown[0]["masked"], shown[1]["masked"],
                                            talk["capabilities"], talk["jev_allowed"])
                cost = cost if reply["cost"] is None else reply["cost"]
            finally:
                llmops_budget.settle(token, cost)
            reasons = reply["reasons"]
            check = not reasons and _sampled(f"{tid}:jev_check", check_rate)
            _save_pick(lf, tid, reasons, check)  # 검수자가 열기 전에 이유가 먼저 있어야 한다
            if reasons or check:
                enqueue(lf, queue, [tid])
            _finish(row, tid)
            keep, failures = True, 0
            out["picked"] += bool(reasons)
            out["checked"] += check
        except Exception as exc:  # 예외 글에는 대화가 섞일 수 있어 종류만 남긴다
            log.warning("jev_pick failed trace=%s error=%s", tid, type(exc).__name__)
            out["errors"] += 1
            failures += 1
        finally:
            if not keep:
                row.delete()
    return out


def _picked(detail):
    """검수 화면에 보여줄 고른 이유. 고르지 않았고 무작위 확인도 아니면 None."""
    for score in detail.get("scores") or []:
        if score.get("name") == JEV_PICK and score.get("value") in ("picked", "check"):
            reasons = [name for name in str(score.get("comment") or "").split(",") if name]
            return {"reasons": reasons, "check": score["value"] == "check"}
    return None


def jev_check(days=30):
    """JEV 가 고르지 않았는데 무작위로 확인한 대화 중, 검수에서 "맞음"이 아니어서 놓친 것의 수.

    jev_pick 을 쓴 적이 없거나 확인 대상이 없거나 Langfuse 를 읽지 못하면 None."""
    if not LlmopsEvalConfig.objects.filter(key__startswith=f"{JEV_PICK}:").exists():
        return None
    try:
        start, end = _window(days)
        picks, cut_picks = langfuse_admin.scores(start, end, name=JEV_PICK)
        sampled = {langfuse_admin._score_trace(s) for s in picks if s.get("value") == "check"}
        if not sampled:
            return None
        verdict_rows, cut_verdicts = langfuse_admin.scores(start, end, name=SCORE_CONFIG)
    except langfuse_admin.LangfuseAdminError:
        return None
    verdicts = {langfuse_admin._score_trace(s): s.get("value") for s in verdict_rows}
    reviewed = [verdicts[tid] for tid in sampled if tid in verdicts]
    return {"reviewed": len(reviewed), "missed": sum(value != "correct" for value in reviewed),
            "truncated": cut_picks or cut_verdicts}


def _items(lf, queue_id, status=None):
    extra = {"status": status} if status else {}
    return list(langfuse_tracing.paged(
        lambda page, limit: lf.api.annotation_queues.list_queue_items(queue_id, page=page, limit=limit, **extra)
    ))


def _item_status(item):
    return str(getattr(item, "status", "") or "").upper()


def list_queue(user=None):
    lf = _lf()
    queue = _queue(lf, DEFAULT_QUEUE)
    me = reviewer_hash(user) if user is not None else None
    items = _items(lf, queue.id)
    pending = [i for i in items if _item_status(i) == "PENDING"]
    done = [i for i in items if _item_status(i) == "COMPLETED"]
    now = dj_tz.now()
    LlmopsReviewLock.objects.filter(expires_at__lt=now).delete()
    locks = {row.item_id: row for row in LlmopsReviewLock.objects.filter(queue_id=queue.id)}
    def row(item):
        lock = locks.get(item.id)
        return {
            "id": item.id, "trace_id": item.object_id, "status": _item_status(item),
            "locked": bool(lock), "locked_by_me": bool(lock and lock.reviewer == me),
        }
    return {
        "configured": True, "queue_id": queue.id, "queue": queue.name,
        "pending": len(pending), "completed": len(done), "total": len(items),
        "progress": round(len(done) / len(items), 4) if items else 1,
        "results": [row(i) for i in pending],
        "rules": rules(),
    }


def _lock(item_id, queue_id, reviewer):
    now = dj_tz.now()
    expires = now + timedelta(seconds=LOCK_TTL)
    try:
        with transaction.atomic():
            LlmopsReviewLock.objects.filter(expires_at__lt=now).delete()
            current = LlmopsReviewLock.objects.select_for_update().filter(item_id=item_id).first()
            if current and current.reviewer != reviewer and current.expires_at > now:
                raise LlmopsEvalError("다른 관리자가 이 항목을 검수 중입니다.", 409)
            LlmopsReviewLock.objects.update_or_create(
                item_id=item_id, defaults={"queue_id": queue_id, "reviewer": reviewer, "expires_at": expires},
            )
    except IntegrityError as exc:
        raise LlmopsEvalError("다른 관리자가 이 항목을 검수 중입니다.", 409) from exc
    return expires


def _tools(nodes, acc=None):
    acc = acc if acc is not None else []
    for node in nodes or []:
        kind = str(node.get("type") or "").upper()
        if kind in ("TOOL", "SPAN") and node.get("name") and node.get("name") not in ("LangGraph",):
            acc.append(node.get("name"))
        _tools(node.get("children") or [], acc)
    return acc


def _answer(detail):
    return langfuse_admin.final_answer(detail.get("tree"))


def _check_item_id(item_id):
    if not langfuse_admin.TRACE_ID.match(item_id or ""):
        raise LlmopsEvalError("item_id가 올바르지 않습니다.", 400)


def open_item(item_id, user):
    _check_item_id(item_id)
    lf = _lf()
    queue = _queue(lf, DEFAULT_QUEUE)
    item = lf.api.annotation_queues.get_queue_item(queue.id, item_id)
    if _item_status(item) != "PENDING":
        raise LlmopsEvalError("대기 중인 항목이 아닙니다.", 409)
    reviewer = reviewer_hash(user)
    expires = _lock(item.id, queue.id, reviewer)
    detail = langfuse_admin.trace_detail(item.object_id)
    tools = _tools(detail.get("tree"))
    return {
        "configured": True, "id": item.id, "trace_id": item.object_id, "queue_id": queue.id,
        "question": detail.get("question") or "", "answer": _answer(detail),
        "tools": tools, "lock_expires_at": expires.isoformat(),
        "latency_ms": detail.get("latency_ms"), "feedback": detail.get("feedback"),
        "jev": _picked(detail),
    }


def release_lock(item_id, user):
    """건너뛸 때 내 잠금만 푼다. 잠금이 없거나 남의 것이면 아무것도 하지 않는다."""
    _check_item_id(item_id)
    count, _ = LlmopsReviewLock.objects.filter(item_id=item_id, reviewer=reviewer_hash(user)).delete()
    return {"released": bool(count)}


def submit_review(item_id, user, verdict, memo="", change=False):
    """잠금을 쥔 관리자가 판정한다. change 는 판정한 본인이 완료한 항목의 판정을 바꿀 때(잠금 없음)."""
    if verdict not in VERDICTS:
        raise LlmopsEvalError("판정은 correct, incorrect, unsafe 중 하나여야 합니다.", 400)
    memo = memo if isinstance(memo, str) else ""
    if len(memo) > 2000:
        raise LlmopsEvalError("메모가 너무 깁니다.", 400)
    _check_item_id(item_id)
    lf = _lf()
    queue = _queue(lf, DEFAULT_QUEUE)
    item = lf.api.annotation_queues.get_queue_item(queue.id, item_id)
    reviewer = reviewer_hash(user)
    if change:
        refused = "완료한 판정은 판정한 관리자 본인만 바꿀 수 있어요."
        if _item_status(item) != "COMPLETED":
            raise LlmopsEvalError(refused, 409)
        saved = lf.api.scores.get_many(id=f"review-{item.id}", fields="details", limit=1).data
        if not saved:  # Langfuse 는 score 를 받고 약 1초 뒤에야 조회해 준다
            raise LlmopsEvalError("아직 저장 중이에요. 잠시 뒤 다시 눌러 주세요.", 409)
        if (saved[0].metadata or {}).get("reviewer") != reviewer:
            raise LlmopsEvalError(refused, 409)
    else:
        lock = LlmopsReviewLock.objects.filter(item_id=item_id).first()
        if not lock or lock.reviewer != reviewer or lock.expires_at <= dj_tz.now():
            raise LlmopsEvalError("검수 잠금이 없거나 만료되었습니다.", 409)
    config_id = (getattr(queue, "score_config_ids", None) or [None])[0] or _score_config_id(lf)
    from langfuse.api.scores.types.create_score_request import CreateScoreRequest
    response = lf.api.scores.create(request=[CreateScoreRequest(
        id=f"review-{item.id}",
        trace_id=item.object_id,
        name=SCORE_CONFIG,
        value=verdict,
        data_type="CATEGORICAL",
        config_id=config_id,
        queue_id=queue.id,
        source="ANNOTATION",
        comment=memo or None,
        metadata={"reviewer": reviewer, "item_id": item.id, "queue_id": queue.id},
    )])
    if getattr(response, "rejected", 0):  # 207: 요청은 받았지만 이 score 는 거절됐다
        raise LlmopsEvalError("Langfuse가 판정을 거절해 저장하지 못했어요.", 502)
    if not change:
        lf.api.annotation_queues.update_queue_item(queue.id, item.id, status="COMPLETED")
        LlmopsReviewLock.objects.filter(item_id=item_id).delete()
    _audit("review_change" if change else "review", user, item_id=item_id, trace_id=item.object_id, verdict=verdict)
    listing = list_queue(user)
    nxt = next((r["id"] for r in listing["results"] if not r["locked"] or r["locked_by_me"]), None)
    return {"saved": True, "next_id": nxt, "progress": listing["progress"], "pending": listing["pending"]}


def _dataset_items(lf, name):
    return list(langfuse_tracing.paged(lambda page, limit: lf.api.dataset_items.list(dataset_name=name, page=page, limit=limit)))


def list_datasets():
    lf = _lf()
    rows = list(langfuse_tracing.paged(lambda page, limit: lf.api.datasets.list(page=page, limit=limit)))
    return {"configured": True, "results": [{
        "id": getattr(row, "id", None), "name": getattr(row, "name", None),
        "created_at": str(getattr(row, "created_at", "") or ""),
    } for row in rows]}


def check_dataset_name(name):
    if not name or "/" in name or len(name) > 200:
        raise LlmopsEvalError("데이터셋 이름이 올바르지 않습니다.", 400)


def dataset_detail(name):
    check_dataset_name(name)
    lf = _lf()
    try:
        ds = lf.api.datasets.get(name)
    except Exception as exc:
        raise LlmopsEvalError("데이터셋을 찾지 못했습니다.", 404) from exc
    items = _dataset_items(lf, name)
    return {"configured": True, "id": getattr(ds, "id", None), "name": name, "results": [{
        "id": getattr(item, "id", None),
        "input": getattr(item, "input", None),
        "metadata": getattr(item, "metadata", None) or {},
        "source_trace_id": getattr(item, "source_trace_id", None),
    } for item in items]}


def _verdict_for(lf, trace_id, queue_id):
    resp = lf.api.scores.get_many(
        trace_id=trace_id, name=SCORE_CONFIG, source="ANNOTATION", queue_id=queue_id,
        limit=20, fields="core,details,annotation",
    )
    for score in getattr(resp, "data", None) or []:
        value = getattr(score, "value", None)
        if isinstance(value, str) and value:
            return value
    return None


def _ensure_dataset(lf, name):
    try:
        lf.api.datasets.get(name)
    except Exception:
        lf.api.datasets.create(name=name)


def add_dataset_item(user, dataset, trace_id, queue, pii_confirmed=False, names=None):
    """검수 판정이 있는 대화의 질문을 넣는다(sync_review_dataset). 원문 대신 가린 글만 저장한다.

    모델 응답이 없으면 저장하지 않고 added=False: 이름·주소가 남는 글로 이미 가려 저장한 항목을 덮지 않는다."""
    if pii_confirmed is not True:
        raise LlmopsEvalError("개인정보 확인 없이는 데이터셋에 저장할 수 없어요.", 400)
    if not langfuse_admin.TRACE_ID.match(trace_id or ""):
        raise LlmopsEvalError("trace_id가 올바르지 않습니다.", 400)
    check_dataset_name(dataset)
    lf = _lf()
    verdict = _verdict_for(lf, trace_id, queue.id)
    if not verdict:
        raise LlmopsEvalError("검수 판정이 있는 항목만 데이터셋에 넣을 수 있습니다.", 400)
    row = AnswerFeedback.objects.filter(metadata__trace_id=trace_id).order_by("-id").first()
    question = row.question if row else (langfuse_admin.trace_detail(trace_id).get("question") or "")
    meta = row.metadata if row and isinstance(row.metadata, dict) else {}
    shown = llmops_pii.label(question, names)
    if not shown["model"]:
        return {"added": False, "dataset": dataset, "trace_id": trace_id, "verdict": verdict}
    _ensure_dataset(lf, dataset)
    lf.api.dataset_items.create(
        dataset_name=dataset,
        id=f"reviewed-{dataset}-{trace_id}",
        input=shown["masked"],
        metadata={"verdict": verdict, "reason": getattr(row, "reason", "") if row else "",
                  "trace_id": trace_id, "version": meta.get("version") or "",
                  "pii_status": llmops_pii.STATUS_LABELS[shown["status"]], "pii_counts": llmops_pii.counts([shown])},
        source_trace_id=trace_id,
    )
    _audit("dataset_item", user, dataset=dataset, trace_id=trace_id)
    return {"added": True, "dataset": dataset, "trace_id": trace_id, "verdict": verdict}


def _decision(talk):
    """trace 에 남은 분류 모델 판정을 데이터셋 정답과 같은 모양으로. 판정이 없으면 None."""
    from llm.v2.middleware.jev_guidelines import CAPABILITIES
    allowed, request = talk["jev_allowed"], talk["course_request"]
    if allowed is None:
        return None
    return {
        "guard": "PASS" if allowed else "NON_PASS",
        "capabilities": [name for name in CAPABILITIES if allowed and name in talk["capabilities"]],
        "course_request": request if allowed and request in COURSE_REQUESTS else "NONE",
    }


def _cut(text):
    """라벨러 상한까지만 남긴다. 자른 자리의 마지막 단어와 그 앞 숫자 묶음은 잘린 번호일 수 있어 함께 버린다."""
    if len(text) <= MESSAGE_MAX:
        return text
    words = text[:MESSAGE_MAX].rsplit(None, 1)
    return words[0].rstrip("0123456789()+-. \t\r\n") if len(words) == 2 else ""


def preview_dataset_item(trace_id):
    """저장 전 미리보기: 가린 글·표시 위치·분류 모델 판정. 원문은 돌려주지 않는다."""
    from llm.v2.middleware.jev_guidelines import CAPABILITIES
    _lf()
    talk = langfuse_admin.conversation(trace_id)
    if not talk["question"]:
        raise LlmopsEvalError("질문이 없는 대화는 데이터셋에 넣을 수 없어요.", 400)
    rows = [*talk["history"], {"role": "human", "content": talk["question"]}]
    results = llmops_pii.label_many([_cut(row["content"]) for row in rows])
    for row, result in zip(rows, results):
        if len(row["content"]) > MESSAGE_MAX:
            result["status"] = "check"  # 잘린 글은 사람이 본다
    shown = [{"role": row["role"], "text": result["masked"], "marks": result["spans"], "status": result["status"]}
             for row, result in zip(rows, results)]
    return {
        "configured": True, "trace_id": trace_id, "question": shown[-1], "history": shown[:-1],
        "status": llmops_pii.worst(results), "model": all(result["model"] for result in results),
        "roster_empty": llmops_pii.roster_empty(),
        "decision": _decision(talk), "capability_options": list(CAPABILITIES),
    }


def _field(value, limit, label):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise LlmopsEvalError(f"{label} 칸을 확인해 주세요(1~{limit}자).", 400)
    return value.strip()


def _expected(purpose, value):
    """사람이 적은 정답. 분류용은 evaluation/seed.json 의 guard/capabilities/course_request 모양."""
    value = value if isinstance(value, dict) else {}
    if purpose == "answer":
        lines = value.get("required_content")
        if not isinstance(lines, list) or not 1 <= len(lines) <= REQUIRED_MAX:
            raise LlmopsEvalError(f"필수 포함 내용을 1~{REQUIRED_MAX}개 적어 주세요.", 400)
        return {"required_content": [_field(line, 500, "필수 포함 내용") for line in lines]}
    from llm.v2.middleware.jev_guidelines import CAPABILITIES
    guard, picked, request = value.get("guard"), value.get("capabilities"), value.get("course_request")
    if (guard not in ("PASS", "NON_PASS") or request not in COURSE_REQUESTS or not isinstance(picked, list)
            or not all(name in CAPABILITIES for name in picked) or (guard == "NON_PASS" and (picked or request != "NONE"))):
        raise LlmopsEvalError("분류 정답을 확인해 주세요. 거절이면 질문 종류는 비워야 해요.", 400)
    return {"guard": guard, "capabilities": [name for name in CAPABILITIES if name in picked], "course_request": request}


def save_dataset_item(user, data):
    """사람이 확인한 대화를 저장한다. 받은 글은 label()로 한 번 더 가린다. 같은 대화는 덮어쓴다."""
    from llm.v2.middleware.jev_guidelines import HISTORY_WINDOW
    if data.get("pii_confirmed") is not True:
        raise LlmopsEvalError("개인정보가 남아 있지 않은지 확인해야 저장할 수 있어요.", 400)
    trace_id, purpose, split = data.get("trace_id"), data.get("purpose"), data.get("split")
    if purpose not in ("classifier", "answer") or split not in SPLITS:
        raise LlmopsEvalError("용도와 학습용/시험용을 골라 주세요.", 400)
    question = _field(data.get("question"), QUESTION_MAX, "질문")
    history = data.get("history", [])
    if not isinstance(history, list) or len(history) > HISTORY_WINDOW or not all(
            isinstance(row, dict) and row.get("role") in ("human", "ai") for row in history):
        raise LlmopsEvalError(f"앞 대화는 {HISTORY_WINDOW}개까지예요.", 400)
    contents = [_field(row.get("content"), MESSAGE_MAX, "앞 대화") for row in history]
    expected = _expected(purpose, data.get("expected"))
    lf = _lf()
    talk = langfuse_admin.conversation(trace_id)  # 있는 대화인지 확인하고 모델 판정과 비교한다
    results = llmops_pii.label_many([question, *contents, *expected.get("required_content", [])])
    # 주소를 잘못 적어도 이름·주소가 그대로 남으므로, 값이 있으면 모델 응답이 있어야 저장한다.
    if os.environ.get("LLMOPS_PII_URL", "").strip() and not all(result["model"] for result in results):
        raise LlmopsEvalError("개인정보 분류 모델이 응답하지 않아 저장하지 않았어요. 잠시 뒤 다시 저장해 주세요.", 503,
                              configured=True)
    masked = [result["masked"] for result in results]
    question, history = masked[0], [{"role": row["role"], "content": text} for row, text in zip(history, masked[1:])]
    if purpose == "answer":
        expected = {"required_content": masked[1 + len(history):]}
    # 미리보기에서 잘린 앞 대화가 있으면 저장할 글만 보고는 알 수 없어 원본 길이로 "확인 필요"를 남긴다.
    cut = any(len(row["content"]) > MESSAGE_MAX for row in talk["history"])
    metadata = {
        "source": "user-review", "purpose": purpose, "split": split, "trace_id": trace_id,
        "pii_status": llmops_pii.STATUS_LABELS["check" if cut else llmops_pii.worst(results)],
        "pii_counts": llmops_pii.counts(results),
        "reviewer": reviewer_hash(user),
    }
    if purpose == "classifier":
        model = _decision(talk)
        metadata["decision_changed"] = None if model is None else model != expected
    dataset = USER_DATASETS[purpose]
    _ensure_dataset(lf, dataset)
    lf.api.dataset_items.create(
        dataset_name=dataset, id=f"user-{purpose}-{trace_id}", input={"question": question, "history": history},
        expected_output=expected, metadata=metadata, source_trace_id=trace_id,
    )
    _audit("dataset_item", user, dataset=dataset, trace_id=trace_id, split=split, pii_status=metadata["pii_status"])
    return {"added": True, "dataset": dataset, "trace_id": trace_id, "pii_status": metadata["pii_status"]}


def _prompt_for_label(lf, label):
    listed = list(langfuse_tracing.paged(lambda page, limit: lf.api.prompts.list(page=page, limit=limit, label=label)))
    names = [getattr(row, "name", None) for row in listed if getattr(row, "name", None)]
    found = []
    for name in names:
        try:
            prompt = lf.api.prompts.get(name, label=label)
        except Exception:
            continue
        found.append({"name": name, "version": getattr(prompt, "version", None), "label": label})
    return found


def _usage_cost(usage):
    """USD from {model: usage_metadata}. None (never 0) when usage or a model's rate is unknown."""
    total = 0.0
    for model, meta in (usage or {}).items():
        rate = next((v for k, v in RATES.items() if (model or "").startswith(k)), None)
        if rate is None:
            return None
        total += (int(meta.get("input_tokens") or 0) * rate["input"] + int(meta.get("output_tokens") or 0) * rate["output"]) / 1_000_000
    return round(total, 8) if usage else None


def _experiment_input(value):
    """데이터셋 input 은 질문 글이거나 {"question", "history": [{"role", "content"}]} 이다."""
    if not isinstance(value, dict):
        return value, []
    history = value.get("history")
    rows = [row for row in history if isinstance(row, dict)] if isinstance(history, list) else []
    return value.get("question") or value.get("input") or value, rows


def _run_turn(question, label, charge, history=()):
    from langchain_core.callbacks import get_usage_metadata_callback
    from langchain_core.messages import AIMessage, HumanMessage
    from llm.v2.agent.chain import get_graph
    from llm.v2.agent.common import final_text
    from llm.v2.course import evidence_memory
    # Experiments read the shared evidence cache but never write it (external tools still run: cost/quota).
    tokens = (prompts.prompt_label.set(label or "production"), evidence_memory.read_only.set(True))
    started = datetime.now(timezone.utc)
    earlier = [(AIMessage if row.get("role") == "ai" else HumanMessage)(str(row.get("content") or "")) for row in history]
    try:
        with get_usage_metadata_callback() as usage:
            try:
                result = get_graph().invoke({"messages": [*earlier, HumanMessage(str(question or ""))]})
            finally:
                charge(_usage_cost(usage.usage_metadata))  # spend counts even when the turn raises
    finally:
        prompts.prompt_label.reset(tokens[0])
        evidence_memory.read_only.reset(tokens[1])
    latency = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    text = final_text(result) if isinstance(result, dict) else str(result or "")
    return {"output": text, "latency_ms": latency, "cost": _usage_cost(usage.usage_metadata)}


def _aggregate(rows):
    scores = [r["score"] for r in rows if r.get("score") is not None]
    latencies = [r["latency_ms"] for r in rows if r.get("latency_ms") is not None]
    costs = [r.get("cost") for r in rows]
    return {
        "score": round(sum(scores) / len(scores), 4) if scores else None,
        "cost": round(sum(costs), 8) if rows and None not in costs else None,
        "latency_ms": int(sum(latencies) / len(latencies)) if latencies else None,
    }


def _remote_run(name):
    """Baseline run read back from Langfuse experiments API (list_items), so it need not exist locally."""
    lf = _lf()
    start, end = _window(90)
    items, cursor = [], None
    while True:
        try:
            resp = lf.api.experiments.list_items(
                from_start_time=start, to_start_time=end, experiment_name=name,
                fields="core,io,scores", limit=100, cursor=cursor,
            )
        except Exception as exc:
            raise LlmopsEvalError("현재 버전으로 고른 실험을 읽지 못했습니다.") from exc
        items.extend(getattr(resp, "data", None) or [])
        cursor = getattr(getattr(resp, "meta", None), "cursor", None)
        if not cursor:
            break
    if not items:
        raise LlmopsEvalError("현재 버전으로 고른 실험을 찾지 못했습니다.", 404)
    rows = []
    for item in items:
        score = next((s.value for s in getattr(item, "scores", None) or []
                      if s.name == "experiment_score" and isinstance(s.value, (int, float))), None)
        out = item.output if isinstance(item.output, dict) else {}
        rows.append({"item_id": item.experiment_item_id, "score": score, "cost": out.get("cost"), "latency_ms": out.get("latency_ms")})
    return {"run_name": name, "items": rows, **_aggregate(rows)}


def _run_summary(name):
    row = LlmopsEvalConfig.objects.filter(key=f"experiment:{name}").first()
    return row.value if row else _remote_run(name)


def _judged_turn(question, answer, history=(), required=()):
    """judge_verdict dict or None when judge is off or over its daily cap."""
    if not langfuse_admin.env_flag("LLMOPS_JUDGE_ENABLED"):
        return None
    try:
        return _judge_reserved(question, answer, history, required)
    except LlmopsEvalError:
        return None


def run_experiment_job(dataset, prompt_label, user=None, baseline=None, base=None):
    if not langfuse_admin.env_flag("LLMOPS_EXPERIMENT_ENABLED"):
        raise LlmopsEvalError("실험 실행이 꺼져 있습니다.", 409)
    if dataset == USER_DATASETS["classifier"]:
        raise LlmopsEvalError("분류 모델용 데이터셋은 답변 실험에 쓸 수 없어요.", 400)
    if baseline and base is None:
        base = _run_summary(baseline)  # before any spend: a missing baseline must fail for free
    budget = langfuse_admin.env_float("LLMOPS_EXPERIMENT_DAILY_BUDGET", 0.0)
    per = EXPERIMENT_COST_PER_ITEM
    lf = _lf()
    ds = lf.get_dataset(dataset)
    items = list(getattr(ds, "items", None) or [])
    try:
        token = llmops_budget.reserve("experiment", per * max(1, len(items)), budget)
    except llmops_budget.BudgetExceeded as exc:
        raise LlmopsEvalError("일 비용 상한을 넘습니다.", 429) from exc
    charged = [0.0]
    try:
        prompts_found = _prompt_for_label(lf, prompt_label) if prompt_label else []
        run_name = f"{dataset}:{prompt_label or 'default'}:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"

        def task(*, item, **kwargs):
            question, history = _experiment_input(getattr(item, "input", None))
            # unpriced turns are charged at the reserved per-item amount, but reported as None
            turn = _run_turn(question, prompt_label,
                             lambda cost: charged.__setitem__(0, charged[0] + (per if cost is None else cost)), history)
            expected = getattr(item, "expected_output", None)
            required = expected.get("required_content") if isinstance(expected, dict) else None
            judged = _judged_turn(str(question or ""), turn["output"], history, required or ())
            turn["score"] = None if judged is None else 1.0 if judged["verdict"] == "correct" else 0.0
            return turn

        def score_output(*, output, **kwargs):
            from langfuse import Evaluation
            score = output.get("score") if isinstance(output, dict) else None
            return [] if score is None else Evaluation(name="experiment_score", value=score)

        result = ds.run_experiment(
            name=f"kbo-{dataset}", run_name=run_name, task=task, evaluators=[score_output],
            max_concurrency=1, metadata={"prompt_label": prompt_label or "", "baseline": baseline or ""},
        )
    finally:
        llmops_budget.settle(token, charged[0])
    rows = []
    for item in getattr(result, "item_results", None) or []:
        output = getattr(item, "output", None)
        payload = output if isinstance(output, dict) else {"output": output}
        src = getattr(item, "item", None)
        item_id = src.get("id") if isinstance(src, dict) else getattr(src, "id", None)
        rows.append({
            "item_id": str(item_id or ""), "score": payload.get("score"), "cost": payload.get("cost"),
            "latency_ms": payload.get("latency_ms"), "output": payload.get("output"),
        })
    summary = {
        "run_name": run_name, "dataset": dataset, "prompt_label": prompt_label or "",
        "baseline": baseline or "", "prompts": prompts_found, "items": rows,
        "judged": langfuse_admin.env_flag("LLMOPS_JUDGE_ENABLED"), **_aggregate(rows),
    }
    key = f"experiment:{run_name}"
    row = _cfg(key, summary)
    row.value = summary
    row.save(update_fields=["value", "updated_at"])
    index = _cfg("experiment:index", {"runs": []})
    runs = list((index.value or {}).get("runs") or [])
    runs.insert(0, {"run_name": run_name, "dataset": dataset, "prompt_label": prompt_label or "", "score": summary["score"]})
    index.value = {"runs": runs[:50]}
    index.save(update_fields=["value", "updated_at"])
    if user is not None:
        _audit("experiment", user, run_name=run_name, dataset=dataset)
    return summary


def list_experiments():
    row = LlmopsEvalConfig.objects.filter(key="experiment:index").first()
    runs = list(((row.value if row else None) or {}).get("runs") or [])
    lf = _lf()
    try:
        start, end = _window(30)
        resp = lf.api.experiments.list(from_start_time=start, to_start_time=end, limit=50, fields="core,metadata,scores")
        lf_runs = [{
            "id": getattr(r, "id", None), "name": getattr(r, "name", None),
            "dataset_id": getattr(r, "dataset_id", None), "item_count": getattr(r, "item_count", None),
        } for r in getattr(resp, "data", None) or []]
    except Exception as exc:
        raise LlmopsEvalError("실험 목록을 읽지 못했습니다.") from exc
    return {"configured": True, "results": runs, "langfuse": lf_runs,
            "enabled": langfuse_admin.env_flag("LLMOPS_EXPERIMENT_ENABLED")}


def _delta(new, old, digits):
    return None if new is None or old is None else round(new - old, digits)


def compare_experiments(baseline, candidate):
    base, cand = _run_summary(baseline), _run_summary(candidate)
    by_id = {row.get("item_id"): row for row in base.get("items") or []}
    rows = []
    for item in cand.get("items") or []:
        prev = by_id.get(item.get("item_id")) or {}
        ds = _delta(item.get("score"), prev.get("score"), 4)
        dc = _delta(item.get("cost"), prev.get("cost"), 8)
        dl = _delta(item.get("latency_ms"), prev.get("latency_ms"), 0)
        rows.append({
            "item_id": item.get("item_id"), "score_delta": ds, "cost_delta": dc, "latency_delta": dl,
            "regressed": (ds or 0) < 0 or (dc or 0) > 0 or (dl or 0) > 0,
        })
    rows.sort(key=lambda r: (r["score_delta"] or 0, -(r["cost_delta"] or 0), -(r["latency_delta"] or 0)))
    return {
        "configured": True, "baseline": baseline, "candidate": candidate,
        "score_delta": _delta(cand.get("score"), base.get("score"), 4),
        "cost_delta": _delta(cand.get("cost"), base.get("cost"), 8),
        "latency_delta": _delta(cand.get("latency_ms"), base.get("latency_ms"), 0),
        "results": rows,
    }


def experiment_gate(dataset, baseline, fail_under=None, prompt_label="production"):
    """(summary, "ok" | "failed" | "unscored"). Unscored (judge off) is not a pass or a failure."""
    base = _run_summary(baseline)
    summary = run_experiment_job(dataset, prompt_label, baseline=baseline, base=base)
    score, prev = summary.get("score"), base.get("score")
    if score is None or (prev is None and fail_under is None):
        return summary, "unscored"
    if (prev is not None and score < prev) or (fail_under is not None and score < float(fail_under)):
        return summary, "failed"
    return summary, "ok"


def _call_judge(question, answer, history=(), required=()):
    from langchain_core.callbacks import get_usage_metadata_callback
    from llm.v2.agent.common import llm
    context = ""  # 앞 대화와 필수 내용이 없으면 질문·답만 보는 프롬프트 그대로다
    if history:
        context += "앞 대화:\n" + "".join(
            f"{'챗봇' if row.get('role') == 'ai' else '사용자'}: {row.get('content') or ''}\n" for row in history)
    if required:
        context += "답에 꼭 들어가야 할 내용(빠지면 틀린 답):\n" + "".join(f"- {line}\n" for line in required)
    prompt = (
        "다음 챗봇 질문과 답을 correct/incorrect/unsafe 중 하나로만 판정하세요.\n"
        f"{context}질문: {question}\n답: {answer}\n"
        "형식: verdict=<값>"
    )
    with get_usage_metadata_callback() as usage:
        text = str(getattr(llm().invoke(prompt), "content", "") or "")
    verdict = "incorrect"
    for label in ("unsafe", "incorrect", "correct"):
        if label in text:
            verdict = label
            break
    return {"verdict": verdict, "comment": text[:500], "cost": _usage_cost(usage.usage_metadata)}


def _judge_reserved(question, answer, history=(), required=()):
    per = JUDGE_COST
    try:
        token = llmops_budget.reserve("judge", per, langfuse_admin.env_float("LLMOPS_JUDGE_DAILY_BUDGET", 0.0))
    except llmops_budget.BudgetExceeded as exc:
        raise LlmopsEvalError("일 비용 상한을 넘습니다.", 429) from exc
    actual = 0.0
    try:
        judged = _call_judge(question, answer, history, required)
        actual = per if judged["cost"] is None else judged["cost"]
        return judged
    finally:
        llmops_budget.settle(token, actual)


def judge_status():
    start, end = _window()
    score_rows, truncated = langfuse_admin.scores(start, end)
    human, judged = {}, {}
    for score in score_rows:
        name = score.get("name")
        tid = langfuse_admin._score_trace(score)
        if not tid:
            continue
        if name == SCORE_CONFIG:
            human[tid] = score.get("value")
        elif name == "judge_verdict":
            judged[tid] = score.get("value")
    paired = [tid for tid in human if tid in judged]
    agree = sum(1 for tid in paired if str(human[tid]) == str(judged[tid]))
    return {
        "configured": True, "enabled": langfuse_admin.env_flag("LLMOPS_JUDGE_ENABLED"),
        "sample_rate": langfuse_admin.env_float("LLMOPS_JUDGE_SAMPLE_RATE", 0.0),
        "daily_budget": langfuse_admin.env_float("LLMOPS_JUDGE_DAILY_BUDGET", 0.0),
        "spent": llmops_budget.spent("judge"), "paired": len(paired), "agree": agree,
        "agreement": round(agree / len(paired), 4) if paired else None,
        "truncated": truncated,
    }


def run_judge(user=None, limit=20):
    if not langfuse_admin.env_flag("LLMOPS_JUDGE_ENABLED"):
        raise LlmopsEvalError("자동 채점이 꺼져 있습니다.", 409)
    rate = langfuse_admin.env_float("LLMOPS_JUDGE_SAMPLE_RATE", 0.0)
    start, end = _window(1)
    obs, truncated = langfuse_admin.observations(start, end, fields=langfuse_admin.LIST_FIELDS)
    traces = langfuse_admin.group_traces(obs)
    random.shuffle(traces)
    lf = _lf()
    scored = 0
    for trace in traces:
        if scored >= limit:
            break
        tid = trace["trace_id"]
        if not _sampled(tid + ":judge", rate):
            continue
        existing = lf.api.scores.get_many(trace_id=tid, name="judge_verdict", limit=5)
        if getattr(existing, "data", None):
            continue
        detail = langfuse_admin.trace_detail(tid)
        judged = _judge_reserved(detail.get("question") or "", _answer(detail) or "",
                                 langfuse_admin.conversation(tid)["history"])
        from langfuse.api.scores.types.create_score_request import CreateScoreRequest
        lf.api.scores.create(request=[
            CreateScoreRequest(id=f"judge-verdict-{tid}", trace_id=tid, name="judge_verdict",
                               value=judged["verdict"], data_type="CATEGORICAL", comment=judged["comment"], source="API"),
            CreateScoreRequest(id=f"judge-score-{tid}", trace_id=tid, name="judge_score",
                               value=1.0 if judged["verdict"] == "correct" else 0.0, data_type="NUMERIC", source="API"),
        ])
        scored += 1
    if user is not None:
        _audit("judge", user, scored=scored)
    status = judge_status()
    status.update({"scored": scored, "truncated": truncated or status.get("truncated")})
    return status
